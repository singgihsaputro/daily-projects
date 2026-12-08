#!/usr/bin/env python3
"""Explain a failed `pod install` (or an Xcode build error caused by CocoaPods) and say what to change.

Pass the saved output of pod install / pod update / flutter build ios / react-native run-ios, and if
you have them the Podfile, Podfile.lock and `pod env` output. Files are recognised by content.

Usage:
  pod_doctor.py pod_output.txt [Podfile] [Podfile.lock] [pod_env.txt] [--json]
Exit codes: 0 nothing to fix, 1 problems found, 2 nothing recognised.
"""
import argparse
import difflib
import json
import os
import re
import sys
from collections import OrderedDict

KNOWN_PODS = """Firebase FirebaseCore FirebaseAuth FirebaseFirestore FirebaseMessaging FirebaseAnalytics
FirebaseCrashlytics FirebaseStorage FirebaseDatabase FirebaseRemoteConfig FirebaseInstallations GoogleUtilities
GoogleDataTransport GoogleAppMeasurement GoogleSignIn GoogleMaps Google-Maps-iOS-Utils GoogleMLKit MLKitVision
nanopb PromisesObjC Alamofire SDWebImage Kingfisher SnapKit Realm RealmSwift Lottie lottie-ios Sentry
OneSignalXCFramework FBSDKCoreKit FBSDKLoginKit Stripe StripePaymentSheet IQKeyboardManagerSwift SwiftyJSON
Moya RxSwift Charts DGCharts Mapbox-iOS-SDK MapboxMaps AppAuth GTMAppAuth GTMSessionFetcher boost glog
RCT-Folly React-Core hermes-engine DoubleConversion Yoga FlipperKit SwiftProtobuf gRPC-Core BoringSSL-GRPC
abseil leveldb-library Flutter""".split()

SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


# ------------------------------------------------------------------ RubyGems-style versions

def vkey(text):
    segs = []
    for p in re.split(r"[.\-]", text.strip()):
        if p.isdigit():
            segs.append((1, int(p), ""))
        elif p:
            segs.append((0, 0, p))
    return segs


def vcmp(a, b):
    ka, kb = vkey(a), vkey(b)
    n = max(len(ka), len(kb))
    ka = ka + [(1, 0, "")] * (n - len(ka))
    kb = kb + [(1, 0, "")] * (n - len(kb))
    return (ka > kb) - (ka < kb)


def bump(v):
    """Upper bound for ~> v: drop the last segment and increment the new last one."""
    parts = [p for p in v.split(".") if p.isdigit()]
    if len(parts) > 1:
        parts = parts[:-1]
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def intervals(req):
    """Requirement like '~> 10.18', '= 7.12.0, ~> 7.8', '>= 1.0' -> (lo, lo_incl, hi, hi_incl)."""
    lo, lo_i, hi, hi_i = None, False, None, False
    for part in req.split(","):
        part = part.strip()
        m = re.match(r"^(~>|>=|<=|!=|=|>|<)?\s*([0-9][0-9A-Za-z.\-]*)$", part)
        if not m:
            continue
        op, v = m.group(1) or "=", m.group(2)
        if op == "!=":
            continue
        new = []
        if op == "=":
            new = [(">=", v), ("<=", v)]
        elif op == "~>":
            new = [(">=", v), ("<", bump(v))]
        else:
            new = [(op, v)]
        for o, x in new:
            if o in (">", ">="):
                if lo is None or vcmp(x, lo) > 0 or (vcmp(x, lo) == 0 and o == ">"):
                    lo, lo_i = x, o == ">="
            else:
                if hi is None or vcmp(x, hi) < 0 or (vcmp(x, hi) == 0 and o == "<"):
                    hi, hi_i = x, o == "<="
    return lo, lo_i, hi, hi_i


def satisfiable(*reqs):
    lo, lo_i, hi, hi_i = None, False, None, False
    for r in reqs:
        a = intervals(r)
        if a[0] is not None and (lo is None or vcmp(a[0], lo) > 0 or (vcmp(a[0], lo) == 0 and not a[1])):
            lo, lo_i = a[0], a[1]
        if a[2] is not None and (hi is None or vcmp(a[2], hi) < 0 or (vcmp(a[2], hi) == 0 and not a[3])):
            hi, hi_i = a[2], a[3]
    if lo is not None and hi is not None:
        c = vcmp(lo, hi)
        if c > 0 or (c == 0 and not (lo_i and hi_i)):
            return False
    return True


def low(req):
    return intervals(req)[0]


def plain(req):
    """'= 7.11.5, ~> 7.8' -> '7.11.5'; requirements without an exact version are kept as written."""
    m = re.search(r"(?:^|,)\s*=\s*([0-9][^,\s]*)", req)
    return m.group(1) if m else req


# ------------------------------------------------------------------ input parsers

CHAIN_RE = re.compile(r"^(?P<name>[A-Za-z0-9_+\-./]+)(?: \((?P<req>[^)]*)\))?(?: was resolved to (?P<ver>[^,\s]+))?"
                      r"(?P<dep>, which depends on)?$")


def parse_conflicts(lines):
    """Parse 'could not find compatible versions for pod' blocks."""
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r'^\[!\] CocoaPods could not find compatible versions for pod "([^"]+)":', lines[i].strip())
        if not m:
            i += 1
            continue
        block = {"pod": m.group(1), "chains": [], "line": lines[i].strip(), "deployment": False}
        section = None
        cur = None
        i += 1
        while i < len(lines):
            raw = lines[i]
            s = raw.strip()
            if s.startswith("Specs satisfying"):
                block["deployment"] = True
                break
            if s.startswith("[!]") or s.startswith("You have either") or s.startswith("You should run") \
                    or s.startswith("Note:"):
                break
            if s.startswith("In snapshot"):
                section, cur = "snapshot", None
            elif s.startswith("In Podfile"):
                section, cur = "podfile", None
            elif not s:
                cur = None
            elif section:
                cm = CHAIN_RE.match(s)
                if cm:
                    item = {"name": cm.group("name"), "req": (cm.group("req") or "").strip(),
                            "ver": cm.group("ver")}
                    if cur is None:
                        cur = {"section": section, "items": []}
                        block["chains"].append(cur)
                    cur["items"].append(item)
                    if not cm.group("dep"):
                        cur = None
            i += 1
        out.append(block)
    return out


def parse_pod_output(text):
    lines = text.replace("\r", "").split("\n")
    seen = bool(re.search(r"(Analyzing dependencies|Pod installation complete|\[!\]|Installing \S+ \(|"
                          r"Downloading dependencies|Generating Pods project|pod install|Pods-|CocoaPods|"
                          r"Podfile|xcodebuild|Xcode build|libarclite|DT_TOOLCHAIN_DIR)", text))
    if not seen:
        return None
    m = re.search(r"Pod installation complete! There (?:are|is) (\d+) dependenc\w+ from the Podfile and (\d+) total "
                  r"pods? installed", text)
    return {"text": text, "lines": lines, "conflicts": parse_conflicts(lines),
            "complete": bool(m), "deps": int(m.group(1)) if m else None, "total": int(m.group(2)) if m else None}


def parse_podfile(text):
    if not re.search(r"^\s*(target\s+['\"]|platform\s+:ios|pod\s+['\"]|use_frameworks!|install!|"
                     r"flutter_install_all_ios_pods|use_react_native!)", text, re.M):
        return None
    if re.search(r"^PODS:", text, re.M):
        return None
    pf = {"platform": None, "platform_line": None, "pods": OrderedDict(), "use_frameworks": None,
          "modular_headers": False, "post_targets": [], "sources": [], "kind": "native", "lines": {}}
    for n, raw in enumerate(text.split("\n"), 1):
        s = raw.split("#", 1)[0].rstrip() if not raw.strip().startswith("#") else ""
        if not s.strip():
            continue
        m = re.match(r"^\s*platform\s+:ios\s*(?:,\s*['\"]([\d.]+)['\"])?", s)
        if m:
            pf["platform"] = m.group(1) or ""
            pf["platform_line"] = n
        m = re.match(r"^\s*pod\s+['\"]([^'\"]+)['\"]\s*(.*)$", s)
        if m:
            rest = m.group(2)
            vm = re.match(r",\s*['\"]([^'\"]+)['\"]", rest)
            pf["pods"][m.group(1)] = {"line": n, "req": vm.group(1) if vm else "",
                                      "git": bool(re.search(r":git\s*=>|git:", rest)),
                                      "pinned": bool(re.search(r":(tag|commit)\s*=>|(tag|commit):", rest)),
                                      "path": bool(re.search(r":path\s*=>|path:", rest))}
        m = re.match(r"^\s*use_frameworks!\s*(.*)$", s)
        if m:
            pf["use_frameworks"] = "static" if "static" in m.group(1) else ("dynamic" if "dynamic" in m.group(1)
                                                                            else "default")
            pf["lines"]["use_frameworks"] = n
        if re.match(r"^\s*use_modular_headers!", s):
            pf["modular_headers"] = True
        m = re.search(r"IPHONEOS_DEPLOYMENT_TARGET['\"]\]\s*=\s*['\"]([\d.]+)['\"]", s)
        if m:
            pf["post_targets"].append((m.group(1), n))
        m = re.match(r"^\s*source\s+['\"]([^'\"]+)['\"]", s)
        if m:
            pf["sources"].append((m.group(1), n))
        if "flutter_install_all_ios_pods" in s or "podhelper" in s:
            pf["kind"] = "flutter"
        if "use_react_native!" in s or "react_native_pods" in s:
            pf["kind"] = "react-native"
        if "capacitor" in s.lower() and pf["kind"] == "native":
            pf["kind"] = "capacitor"
    return pf


def parse_lock(text):
    if not re.search(r"^PODS:", text, re.M) or not re.search(r"^(COCOAPODS|PODFILE CHECKSUM):", text, re.M):
        return None
    lock = {"pods": OrderedDict(), "cocoapods": None, "spec_repos": []}
    m = re.search(r"^COCOAPODS:\s*(\S+)", text, re.M)
    if m:
        lock["cocoapods"] = m.group(1)
    section = None
    for raw in text.split("\n"):
        if re.match(r"^[A-Z][A-Z ]+:", raw):
            section = raw.split(":")[0]
            continue
        if section == "PODS":
            m = re.match(r"^  - \"?([^\s\"(]+) \(([^)]+)\)", raw)
            if m:
                lock["pods"][m.group(1)] = m.group(2)
        elif section == "SPEC REPOS":
            m = re.match(r"^  \"?([^\":]+)\"?:\s*$", raw)
            if m:
                lock["spec_repos"].append(m.group(1))
    return lock


def parse_env(text):
    out = {}
    for key, rx in (("cocoapods", r"^\s*CocoaPods\s*:\s*(\S+)"), ("ruby", r"^\s*Ruby\s*:\s*(.+)$"),
                    ("xcode", r"^\s*Xcode\s*:\s*(\S+)"), ("rubygems", r"^\s*RubyGems\s*:\s*(\S+)"),
                    ("host", r"^\s*Host\s*:\s*(.+)$")):
        m = re.search(rx, text, re.M)
        if m:
            out[key] = m.group(1).strip()
    if re.search(r"^\s*Ruby lib dir\s*:\s*/System/Library/", text, re.M):
        out["system_ruby"] = True
    if not out:
        m = re.match(r"\s*(\d+\.\d+\.\d+)[ \t]*(?:\n|$)", text)
        if m:
            out["cocoapods"] = m.group(1)
        m = re.search(r"^Xcode (\d+(?:\.\d+)*)\s*$", text, re.M)
        if m:
            out["xcode"] = m.group(1)
        m = re.search(r"^ruby (\d+\.\d+\.\d+)", text, re.M)
        if m:
            out["ruby"] = text.strip().split("\n")[0]
    return out or None


# ------------------------------------------------------------------ report

class Report(object):
    def __init__(self):
        self.items = []

    def has(self, kind):
        return any(i["kind"] == kind for i in self.items)

    def add(self, kind, severity, title, detail, fix, evidence=None, commands=None):
        if any(i["kind"] == kind and i["title"] == title for i in self.items):
            return
        self.items.append({"kind": kind, "severity": severity, "title": title, "detail": detail,
                           "fix": list(fix), "evidence": [e for e in (evidence or []) if e][:3],
                           "commands": list(commands or [])})

    def sorted(self):
        return sorted(self.items, key=lambda f: SEV_ORDER[f["severity"]])


def first_line(text, pattern):
    m = re.search(r"^.*(?:%s).*$" % pattern, text, re.M)
    return m.group(0).strip()[:300] if m else ""


def podfile_at(ctx, what):
    pf = ctx["podfile"]
    if not pf:
        return ""
    if what == "platform" and pf["platform_line"]:
        return " (Podfile line %d)" % pf["platform_line"]
    if what in pf["pods"]:
        return " (Podfile line %d)" % pf["pods"][what]["line"]
    return ""


def ios_cd(ctx):
    kind = ctx["podfile"]["kind"] if ctx["podfile"] else None
    if kind is None and ctx["pod"]:
        kind = framework_of(ctx, [c for b in ctx["pod"]["conflicts"] for c in b["chains"]])
    return {"flutter": "cd ios && ", "react-native": "cd ios && ", "capacitor": "cd ios/App && "}.get(kind, "")


def framework_of(ctx, chains):
    kind = ctx["podfile"]["kind"] if ctx["podfile"] else None
    for c in chains:
        r = c["items"][0]["req"]
        if ".symlinks/plugins" in r:
            return "flutter"
        if "node_modules" in r:
            return "react-native"
    return kind


def root_label(item):
    r = item["req"]
    m = re.search(r"\.symlinks/plugins/([^/`]+)", r) or re.search(r"node_modules/((?:@[^/]+/)?[^/`]+)", r)
    pkg = m.group(1) if m else None
    s = item["name"]
    if item.get("ver"):
        s += " " + item["ver"]
    return s, pkg


def advise_conflict(ctx, block, rep):
    pod = block["pod"]
    reqs = []
    for c in block["chains"]:
        target = c["items"][-1]
        root = c["items"][0]
        parent = c["items"][-2] if len(c["items"]) > 2 else None
        reqs.append({"section": c["section"], "req": target["req"], "target": target["name"], "root": root,
                     "parent": parent})
    ctx["requirements"].append({"pod": pod, "reqs": [{"from": "Podfile.lock" if r["section"] == "snapshot" else
                                                      (root_label(r["root"])[1] or root_label(r["root"])[0]),
                                                      "via": r["parent"]["name"] if r["parent"] else "",
                                                      "requires": "%s (%s)" % (r["target"], r["req"])}
                                                     for r in reqs]})
    if block["deployment"]:
        return
    snap = [r for r in reqs if r["section"] == "snapshot"]
    pfile = [r for r in reqs if r["section"] == "podfile"]
    evidence = [block["line"]]
    fw = framework_of(ctx, [c for c in block["chains"] if c["section"] == "podfile"])
    # pairs in the Podfile that cannot be met together
    bad = []
    for i, a in enumerate(pfile):
        for b in pfile[i + 1:]:
            if a["req"] and b["req"] and not satisfiable(a["req"], b["req"]):
                bad.append((a, b))
    if bad:
        a, b = bad[0]
        old, new = (a, b) if low(a["req"]) and low(b["req"]) and vcmp(low(a["req"]), low(b["req"])) < 0 else (b, a)
        o_label, o_pkg = root_label(old["root"])
        n_label, n_pkg = root_label(new["root"])
        fixes = []
        if fw == "flutter" and o_pkg and n_pkg:
            fixes.append("%s is behind %s: upgrade the Flutter plugins together so they use the same %s: "
                         "`flutter pub upgrade --major-versions %s %s` (keep every firebase_* or google_* plugin "
                         "on the same release train), then `cd ios && pod update %s`." % (
                             o_pkg, n_pkg, pod.split("/")[0], o_pkg, n_pkg, pod.split("/")[0]))
            fixes.append("`flutter pub outdated` shows which plugins are behind; FlutterFire plugins of one "
                         "release all use the same Firebase SDK.")
        elif fw == "react-native" and o_pkg and n_pkg:
            fixes.append("%s is behind %s: install matching versions (packages from one family such as "
                         "@react-native-firebase/* must share one version): `npm install %s@<same version> "
                         "%s@<same version>`, then `cd ios && pod update %s`." % (
                             o_pkg, n_pkg, o_pkg, n_pkg, pod.split("/")[0]))
        else:
            fixes.append("%s needs %s (%s) and %s needs %s (%s): update %s to a version that uses %s (%s), "
                         "or hold %s back. Then run `pod update %s`." % (
                             o_label, pod, old["req"], n_label, pod, new["req"], old["root"]["name"], pod,
                             new["req"], new["root"]["name"], pod.split("/")[0]))
        fixes.append("Do not pin %s in the Podfile to force one side: the library on the other side was "
                     "written for its own version and then fails to compile or crashes." % pod)
        rep.add("conflict", "error", "%s: %s and %s need versions that cannot both be met" % (
            pod, o_pkg or old["root"]["name"], n_pkg or new["root"]["name"]),
            "%s requires %s (%s); %s requires %s (%s)." % (o_label, pod, old["req"], n_label, pod, new["req"]),
            fixes, evidence)
        return
    # the lockfile pins a version the Podfile no longer accepts
    stale = [(s, p) for s in snap for p in pfile if s["req"] and p["req"] and not satisfiable(s["req"], p["req"])]
    if stale or (snap and pfile):
        s, p = stale[0] if stale else (snap[0], pfile[0])
        name = pod.split("/")[0]
        rep.add("lock_stale", "error", "Podfile.lock pins %s %s, but %s now needs %s %s" % (
            s["target"], plain(s["req"]), root_label(p["root"])[1] or root_label(p["root"])[0], p["target"],
            plain(p["req"])),
            "A dependency was upgraded (often by `flutter pub upgrade`, `npm install` or a Podfile edit) and the "
            "lockfile still holds the old version.",
            ["Update just that pod and what depends on it: `%spod update %s`, then commit the new Podfile.lock." % (
                ios_cd(ctx), name),
             "If the spec repo is old too: `pod install --repo-update`.",
             "After a framework upgrade that changed many pods, `pod update` with no names re-resolves "
             "everything."],
            evidence, ["%spod update %s" % (ios_cd(ctx), name)])
        return
    rep.add("conflict", "error", "No version of %s satisfies every requirement" % pod,
            "; ".join("%s needs %s" % (root_label(r["root"])[0], r["req"]) for r in reqs if r["req"]),
            ["Run `pod install --repo-update`: a stale local spec repo is the most common cause.",
             "If it persists, one of the requirements asks for a version that does not exist on trunk; update "
             "the library that declares it."], evidence)


CATALOG = [
    # (kind, severity, regex, title, detail, fixes, commands)
    ("deployment_target", "error",
     r"Specs satisfying the `([^`]+)` dependency were found, but they required a higher minimum deployment target",
     "{0} needs a higher iOS deployment target than the Podfile's platform",
     "The pod exists, but its podspec needs a newer iOS than the platform the Podfile resolves for{plat}.",
     ["Find the minimum: `pod spec cat {name}` and look at \"platforms\" (or the library's release notes).",
      "Raise `platform :ios, '<that version>'` in the Podfile{plat_at} and IPHONEOS_DEPLOYMENT_TARGET of the app "
      "target in Xcode to the same value, then `pod install`.",
      "If you cannot raise it, pin the dependency to the last version that supports your target."], []),
    ("not_found", "error", r"Unable to find a specification for [`\"']([^`\"']+)[`\"']",
     "CocoaPods cannot find a pod named {0}",
     "None of the spec sources (trunk, plus any `source` lines in the Podfile) has a pod with this name.",
     ["{typo}Run `pod install --repo-update` in case the local spec index is old.",
      "For a private pod, add its spec repo at the top of the Podfile (`source 'https://.../Specs.git'` and keep "
      "`source 'https://cdn.cocoapods.org/'`), or point the pod at its repository with :git and :tag.",
      "The CocoaPods trunk was announced to become read-only on 2 December 2026: a library that moved to Swift "
      "Package Manager may not publish new pods; add it with SPM in Xcode instead."], []),
    ("no_spec_version", "error", r"None of your spec sources contain a spec satisfying the dependency: `([^`]+)`",
     "No published version matches {0}",
     "The pod exists but no version fits the requirement.",
     ["Run `pod install --repo-update` (the local index may predate the release).",
      "Check the requirement for a typo or a version that was never released: `pod search {name}` or "
      "`pod trunk info {name}` lists versions.",
      "The CocoaPods trunk was announced to become read-only on 2 December 2026, so newer releases of some "
      "libraries exist only as Swift packages; pin the last pod version or move the library to SPM."], []),
    ("cdn", "error", r"CDN: (\S+) URL couldn't be downloaded: (\S+)",
     "The CocoaPods CDN could not be reached",
     "Downloading the spec index from {1} failed (network, proxy or a blocked host).",
     ["Retry; check the proxy (`export https_proxy=...`) and that cdn.cocoapods.org is reachable from this "
      "machine or CI runner.",
      "On CI, cache ~/.cocoapods/repos and Pods/ keyed on Podfile.lock so fewer downloads are needed.",
      "If one file keeps failing, clear the cached index: `pod repo remove trunk` then `pod install`."], []),
    ("download", "error", r"\[!\] Error installing (\S+)",
     "Downloading the source of {0} failed",
     "CocoaPods resolved the version but could not fetch its files.",
     ["Read the lines after the error: `curl` errors mean network or proxy; `Verification checksum was "
      "incorrect` means the download URL now serves a different file (update the library that pins it); "
      "`could not read Username` means a private git repository needs credentials (SSH key or token on CI)."],
     []),
    ("generated_xcconfig", "error", r"Generated\.xcconfig must exist",
     "Flutter's Generated.xcconfig is missing",
     "pod install ran before Flutter generated the iOS config files.",
     ["Run `flutter pub get` in the project root first (or `flutter precache --ios` on a fresh CI machine), "
      "then `cd ios && pod install`."], ["flutter pub get && cd ios && pod install"]),
    ("node_modules", "error",
     r"(cannot load such file -- \S*node_modules\S*|Cannot find module '[^']*react-native[^']*'|"
     r"node_modules/react-native/scripts/react_native_pods)",
     "React Native's node_modules are missing or out of date",
     "The Podfile loads scripts from node_modules, which were not installed (or a different version is).",
     ["Install JS dependencies first: `npm install` (or `yarn`), then `cd ios && pod install`.",
      "With the React Native Gemfile: `bundle install` once, then `bundle exec pod install`."],
     ["npm install && cd ios && bundle exec pod install"]),
    ("no_podfile", "error", r"No `Podfile' found in the project directory",
     "pod install was run outside the folder with the Podfile",
     "", ["Run it from the iOS folder: `cd ios && pod install`."], []),
    ("invalid_podfile", "error", r"Invalid `Podfile` file: (.+)",
     "The Podfile has an error: {0}",
     "The Podfile is Ruby; the message names the line that failed.",
     ["Fix the line it names (an unclosed quote or `do`/`end`, a missing comma between options)."], []),
    ("ffi", "error",
     r"(ffi_c\.bundle|Init_ffi_c|incompatible architecture \(have '(x86_64|arm64)', need)",
     "Ruby's ffi gem is built for the wrong architecture",
     "CocoaPods was installed into a Ruby whose native ffi extension does not match this Mac's CPU "
     "(typical after moving to Apple Silicon or mixing Rosetta terminals).",
     ["Install CocoaPods with Homebrew (`brew install cocoapods`) or in a Ruby from rbenv/asdf, not the system "
      "Ruby, and make sure the terminal is not running under Rosetta (`arch` prints arm64).",
      "If you must keep this Ruby: `gem uninstall ffi && gem install ffi`, or `gem pristine ffi`."], []),
    ("activesupport_logger", "error", r"uninitialized constant ActiveSupport::LoggerThreadSafeLevel::Logger",
     "activesupport breaks with the installed concurrent-ruby",
     "concurrent-ruby 1.3.5 stopped loading Ruby's Logger, which older activesupport 7.0 releases relied on; "
     "CocoaPods crashes before it reads the Podfile.",
     ["With a Gemfile (React Native projects have one): add `gem 'concurrent-ruby', '< 1.3.4'`, run "
      "`bundle install`, then `bundle exec pod install`.",
      "Or move to a fixed activesupport (7.0.8.7 or later): `bundle update activesupport`, or "
      "`gem update activesupport` without a Gemfile."],
     []),
    ("ruby_version", "error", r"(requires Ruby version >= ?([\d.]+)|to support your Ruby & RubyGems was)",
     "The Ruby running CocoaPods is too old",
     "A gem CocoaPods needs does not support this Ruby (macOS's built-in Ruby 2.6 is the usual one).",
     ["Use Homebrew (`brew install cocoapods`) or a current Ruby from rbenv/asdf, then reinstall CocoaPods "
      "there. Do not `sudo gem install` into the system Ruby."], []),
    ("encoding", "error", r"Unicode Normalization not appropriate for ASCII-8BIT",
     "The terminal's locale is not UTF-8",
     "CocoaPods needs a UTF-8 locale.",
     ["Add `export LANG=en_US.UTF-8` to the shell profile (and the CI job), open a new terminal, retry."], []),
    ("object_version", "error", r"Unable to find compatibility version string for object version `(\d+)`",
     "This CocoaPods cannot read the Xcode project format (objectVersion {0})",
     "The project was saved by a newer Xcode than the xcodeproj gem bundled with this CocoaPods knows.",
     ["Update CocoaPods (1.16 or later): `brew upgrade cocoapods` or `gem install cocoapods` (or update the "
      "version in the Gemfile and `bundle update cocoapods`).",
      "Or in Xcode, Project > File inspector > Project Format, choose an older format, save, and retry."], []),
    ("lockfile_version", "warning",
     r"version of CocoaPods used to generate the lockfile \(([\d.]+)\) is higher than the version of the current "
     r"executable \(([\d.]+)\)",
     "This machine runs CocoaPods {1}, the lockfile was made with {0}",
     "An older CocoaPods may resolve or generate the project differently from the teammate or CI that wrote "
     "Podfile.lock.",
     ["Install the same version everywhere (pin it in a Gemfile and use `bundle exec pod install`), "
      "here: `gem install cocoapods -v {0}` or `brew upgrade cocoapods`."], []),
    ("sandbox_sync", "error", r"The sandbox is not in sync with the Podfile\.lock",
     "Xcode says the Pods folder does not match Podfile.lock",
     "Podfile.lock changed (pull, branch switch, upgrade) but `pod install` was not run, or Xcode opened "
     "the .xcodeproj instead of the .xcworkspace.",
     ["Run `cd ios && pod install`, then open the .xcworkspace.",
      "On CI, run pod install before building, and if you cache Pods/, key the cache on Podfile.lock."], []),
    ("libarclite", "error", r"SDK does not contain 'libarclite'",
     "A pod targets an iOS version older than current Xcode can build",
     "Xcode 14.3 and later dropped libarclite; pods whose own deployment target is below iOS 11 fail to link.",
     ["Raise every pod's deployment target in a post_install hook (see the command below); use the Podfile's "
      "platform version, at least 12.0.",
      "Better long-term: update the old pods, which usually set a current minimum."],
     ["post_install do |installer|\n  installer.pods_project.targets.each do |t|\n    t.build_configurations.each "
      "do |c|\n      c.build_settings['IPHONEOS_DEPLOYMENT_TARGET'] = '12.0'\n    end\n  end\nend"]),
    ("dt_toolchain", "error", r"DT_TOOLCHAIN_DIR cannot be used to evaluate",
     "CocoaPods is too old for Xcode 15",
     "Pods generated by CocoaPods before 1.13 use DT_TOOLCHAIN_DIR, which Xcode 15 rejects.",
     ["Update CocoaPods to 1.13 or later (`brew upgrade cocoapods` or `gem install cocoapods`), then run "
      "`pod install` again to regenerate the Pods project."], []),
    ("script_sandbox", "error", r"Sandbox: (rsync|bash|cp|mkdir)\S*\(\d+\) deny\(1\) file-(write|read)",
     "Xcode's user script sandboxing blocks the CocoaPods scripts",
     "Xcode 15 turned on ENABLE_USER_SCRIPT_SANDBOXING for new projects; the [CP] Embed Pods Frameworks and "
     "resource scripts write outside the allowed paths.",
     ["In the app target's Build Settings, set User Script Sandboxing (ENABLE_USER_SCRIPT_SANDBOXING) to No."],
     []),
    ("multiple_commands", "error", r"Multiple commands produce '([^']+)'",
     "Two build steps write the same file: {0}",
     "Two pods (or a pod and the app) copy a file with the same name into the app bundle.",
     ["Look at the two producers listed under the error. Update those pods (newer ones ship resource bundles).",
      "If the app target also copies the file, remove it from the app's Copy Bundle Resources phase."], []),
    ("static_binaries", "error", r"target has transitive dependencies that include statically linked binaries",
     "use_frameworks! with pods that ship static binaries",
     "Dynamic frameworks cannot embed the static binary frameworks some pods ship (Firebase, Google SDKs).",
     ["Use static linkage: `use_frameworks! :linkage => :static`{uf_at}, then `pod install`."], []),
    ("modular_headers", "error", r"The following Swift pods cannot yet be integrated as static libraries",
     "A Swift pod depends on an Objective-C pod without module maps",
     "Without use_frameworks!, Swift pods need their dependencies to define modules.",
     ["Add `use_modular_headers!` near the top of the Podfile, or `:modular_headers => true` on the pods it "
      "names; or use `use_frameworks! :linkage => :static`."], []),
    ("swift_version", "error", r"Unable to determine Swift version for the following pods",
     "A pod does not declare its Swift version",
     "With use_frameworks!, CocoaPods needs swift_version from every Swift pod.",
     ["Update the pod; or set SWIFT_VERSION for it in a post_install hook."], []),
    ("no_module", "error", r"(?:No such module|Module) '([^']+)'(?: not found)?",
     "Xcode cannot find the module {0}",
     "The Pods were not built with the app: usually the .xcodeproj was opened instead of the .xcworkspace, or "
     "pod install did not run after the dependency was added.",
     ["Run `cd ios && pod install`, open the .xcworkspace, and build again.",
      "For Flutter or React Native, run the framework's dependency step first (flutter pub get / npm install)."],
     []),
    ("simulator_arch", "error",
     r"building for iOS Simulator, but linking in (?:object file|dylib) built for iOS, file '([^']+)'",
     "A pod's binary has no slice for the Apple Silicon simulator",
     "The library ships an old .framework built only for devices (arm64) and Intel simulators.",
     ["Update the pod to a version that ships an XCFramework.",
      "If there is none, remove any EXCLUDED_ARCHS hacks you added and ask the vendor; test on a device "
      "meanwhile."], []),
    ("override_setting", "warning", r"target overrides the `([A-Z_]+)` build setting",
     "The app target overrides {0}, hiding the value CocoaPods sets",
     "", ["In the target's Build Settings, add `$(inherited)` to {0} (or delete the override)."], []),
    ("no_platform", "warning", r"Automatically assigning platform `iOS` with version `([\d.]+)`",
     "The Podfile does not set a platform (CocoaPods picked iOS {0})",
     "Without `platform :ios`, pods resolve against a default that may not match the app's deployment target.",
     ["Uncomment or add `platform :ios, '<your deployment target>'` at the top of the Podfile."], []),
]


def apply_catalog(ctx, rep):
    text = ctx["pod"]["text"] if ctx["pod"] else ""
    pf = ctx["podfile"]
    for kind, sev, rx, title, detail, fixes, cmds in CATALOG:
        m = re.search(rx, text)
        if not m:
            continue
        if kind == "no_module" and ctx["pod"]["complete"] and not re.search(r"error:", text):
            continue
        groups = [g or "" for g in m.groups()] + ["", "", ""]
        name = re.split(r"[ (/]", groups[0].strip())[0] if groups[0] else ""
        typo = ""
        if kind == "not_found":
            base = groups[0].split("/")[0]
            close = difflib.get_close_matches(base, KNOWN_PODS, n=1, cutoff=0.75)
            if close and close[0] != base:
                typo = "Did you mean %s? Fix the name%s. " % (close[0], podfile_at(ctx, groups[0]) or
                                                              podfile_at(ctx, base))
        auto = re.search(r"Automatically assigning platform `iOS` with version `([\d.]+)`", text)
        if pf and pf["platform"]:
            plat = " (iOS %s)" % pf["platform"]
        elif auto:
            plat = " (none is set, so CocoaPods used iOS %s)" % auto.group(1)
        elif pf:
            plat = " (the Podfile sets none, so CocoaPods uses its default)"
        else:
            plat = ""
        fmt = {"plat": plat,
               "plat_at": podfile_at(ctx, "platform"), "name": name, "typo": typo,
               "uf_at": " (Podfile line %d)" % pf["lines"]["use_frameworks"] if pf and pf["lines"].get(
                   "use_frameworks") else ""}
        t = title.format(*groups, **fmt)
        d = detail.format(*groups, **fmt)
        fx = [f.format(*groups, **fmt) for f in fixes]
        start = text.rfind("\n", 0, m.start()) + 1
        end = text.find("\n", m.end())
        rep.add(kind, sev, t, d, fx, [text[start:end if end >= 0 else len(text)].strip()[:300]], cmds)


def check_podfile(ctx, rep):
    pf = ctx["podfile"]
    if not pf:
        return
    if pf["platform"] is None and not rep.has("no_platform"):
        rep.add("no_platform", "warning", "The Podfile does not set a platform",
                "Without `platform :ios`, CocoaPods assumes a default and pods may resolve for the wrong iOS "
                "version.", ["Add `platform :ios, '<your deployment target>'` at the top of the Podfile."])
    elif pf["platform"] and vcmp(pf["platform"], "12.0") < 0:
        rep.add("old_platform", "warning", "platform :ios, '%s' is below what current Xcode builds" % pf["platform"],
                "Xcode 15 and later support deployment targets from iOS 12.0.",
                ["Raise it to at least 12.0 (most current SDKs need 13.0 or later)%s." % podfile_at(ctx, "platform")])
    for v, n in pf["post_targets"]:
        if pf["platform"] and vcmp(v, pf["platform"]) < 0:
            rep.add("post_install_target", "warning", "post_install sets pods to iOS %s, below the platform %s" % (
                v, pf["platform"]), "Line %d lowers every pod's deployment target." % n,
                    ["Set it to the platform version ('%s') or delete the line." % pf["platform"]])
    for name, p in pf["pods"].items():
        if p["git"] and not p["pinned"]:
            rep.add("git_unpinned", "info", "Pod %s comes from git without :tag or :commit" % name,
                    "Each install can take a different commit (Podfile line %d)." % p["line"],
                    ["Add `:tag => 'x.y.z'` or `:commit => '<sha>'`."])
    for url, n in pf["sources"]:
        if "github.com/CocoaPods/Specs" in url:
            rep.add("git_specs", "info", "The Podfile uses the git Specs repo (line %d)" % n,
                    "Cloning the full Specs repository is slow; the CDN source is the default since CocoaPods 1.8.",
                    ["Replace it with `source 'https://cdn.cocoapods.org/'` unless you need the git source."])


def check_env(ctx, rep):
    env = ctx["env"] or {}
    cp = env.get("cocoapods")
    xc = env.get("xcode")
    lock_cp = ctx["lock"]["cocoapods"] if ctx["lock"] else None
    if cp and xc:
        if vcmp(xc, "15") >= 0 and vcmp(cp, "1.13") < 0 and not rep.has("dt_toolchain"):
            rep.add("dt_toolchain", "error", "CocoaPods %s is too old for Xcode %s" % (cp, xc),
                    "Pods projects from CocoaPods before 1.13 fail on Xcode 15 and later (DT_TOOLCHAIN_DIR).",
                    ["Update CocoaPods to the current release and run `pod install` again."])
        elif vcmp(xc, "16") >= 0 and vcmp(cp, "1.16") < 0 and not rep.has("object_version"):
            rep.add("object_version", "warning", "CocoaPods %s may not read projects saved by Xcode %s" % (cp, xc),
                    "Xcode 16 can save projects in a format (objectVersion 70) that CocoaPods before 1.16 rejects.",
                    ["Update CocoaPods to 1.16 or later."])
    if cp and lock_cp and vcmp(lock_cp, cp) > 0 and not rep.has("lockfile_version"):
        rep.add("lockfile_version", "warning", "This machine runs CocoaPods %s, the lockfile was made with %s" % (
            cp, lock_cp), "An older CocoaPods may resolve or generate the project differently.",
                ["Use the same version everywhere: pin it in a Gemfile and run `bundle exec pod install`."])
    ruby = env.get("ruby", "")
    if re.search(r"ruby 2\.[0-6]\.", ruby) and ("universal" in ruby or env.get("system_ruby")):
        rep.add("system_ruby", "warning", "CocoaPods runs on macOS's built-in Ruby (%s)" % ruby.split(" (")[0],
                "The system Ruby is old and needs sudo to install gems; current CocoaPods dependencies drop it.",
                ["Install CocoaPods with Homebrew or a Ruby from rbenv/asdf."])


def analyze(pod, podfile, lock, env):
    ctx = {"pod": pod, "podfile": podfile, "lock": lock, "env": env, "requirements": []}
    rep = Report()
    if pod:
        for block in pod["conflicts"]:
            advise_conflict(ctx, block, rep)
        apply_catalog(ctx, rep)
        if not pod["complete"] and not rep.items and re.search(r"^\[!\]", pod["text"], re.M):
            line = first_line(pod["text"], r"^\[!\]")
            rep.add("unexplained", "warning", "pod install failed with a message this tool does not know",
                    line, ["Run `pod install --verbose` and read the lines before the [!] message; pass that output "
                           "here again."], [line])
    check_podfile(ctx, rep)
    check_env(ctx, rep)
    findings = rep.sorted()
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    if errors or warnings:
        first = (errors or warnings)[0]
        rest = len(errors) + len(warnings) - 1
        verdict = first["title"] + (" (and %d more problem%s)" % (rest, "s" if rest > 1 else "") if rest else "")
    elif pod and pod["complete"]:
        verdict = "pod install completed: %s dependencies, %s pods; nothing to fix" % (pod["deps"], pod["total"])
    else:
        verdict = "Nothing to fix"
    return {"verdict": verdict, "findings": findings, "requirements": ctx["requirements"],
            "framework": (podfile or {}).get("kind") or (framework_of(ctx, [c for b in (pod or {}).get(
                "conflicts", []) for c in b["chains"]]) if pod else None),
            "versions": {"cocoapods": (env or {}).get("cocoapods"), "xcode": (env or {}).get("xcode"),
                         "ruby": (env or {}).get("ruby"), "lockfile_cocoapods": (lock or {}).get("cocoapods")},
            "inputs": []}


def to_markdown(res):
    out = ["# pod install report", "", "**Verdict:** %s" % res["verdict"], ""]
    read = "; ".join("%s (%s)" % (i["file"], i["found"]) for i in res["inputs"])
    meta = ["%s %s" % (k, v) for k, v in (("CocoaPods", res["versions"]["cocoapods"]),
                                          ("Xcode", res["versions"]["xcode"]),
                                          ("lockfile made by CocoaPods", res["versions"]["lockfile_cocoapods"]))
            if v]
    if res["framework"] and res["framework"] != "native":
        meta.insert(0, "%s project" % {"flutter": "Flutter", "react-native": "React Native",
                                       "capacitor": "Capacitor"}.get(res["framework"], res["framework"]))
    out += ["Read: %s.%s" % (read, (" " + ", ".join(meta) + ".") if meta else ""), ""]
    if res["findings"]:
        out += ["## Findings", ""]
        for n, f in enumerate(res["findings"], 1):
            out += ["### %d. %s (%s)" % (n, f["title"], f["severity"]), ""]
            if f["detail"]:
                out += [f["detail"], ""]
            if f["fix"]:
                out += ["**Fix:**", ""] + ["%d. %s" % (i, x) for i, x in enumerate(f["fix"], 1)] + [""]
            if f["commands"]:
                out += ["```ruby" if "do |" in f["commands"][0] else "```bash"] + f["commands"] + ["```", ""]
            if f["evidence"]:
                out += ["Evidence:", ""] + ["- `%s`" % e.replace("`", "'") for e in f["evidence"]] + [""]
    if res["requirements"]:
        out += ["## Who requires what", "", "| Pod | Required by | Via | Requirement |", "|---|---|---|---|"]
        for r in res["requirements"]:
            for x in r["reqs"]:
                out.append("| %s | %s | %s | `%s` |" % (r["pod"], x["from"], x["via"] or "-", x["requires"]))
        out.append("")
    return "\n".join(out)


def merge_output(pod, x):
    if not pod:
        return x
    pod["text"] += "\n" + x["text"]
    pod["lines"] += x["lines"]
    pod["conflicts"] += x["conflicts"]
    pod["complete"] = pod["complete"] or x["complete"]
    pod["deps"] = pod["deps"] or x["deps"]
    pod["total"] = pod["total"] or x["total"]
    return pod


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain a failed pod install and say what to change.")
    ap.add_argument("files", nargs="+", help="pod install output, Podfile, Podfile.lock, `pod env` output")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    pod = podfile = lock = None
    env = {}
    inputs = []
    for p in args.files:
        try:
            with open(p, "rb") as fh:
                text = fh.read().decode("utf-8", "replace").replace("\r", "")
        except (IOError, OSError) as e:
            print("Cannot read %s: %s" % (p, e))
            return 2
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        found = []
        if re.search(r"^### Stack", text, re.M):
            # `pod env`: versions, then the Podfile in a code block
            e = parse_env(text)
            if e:
                env.update(e)
                found.append("versions")
            m = re.search(r"^### Podfile\s*\n+```(?:ruby)?\n(.*?)\n```", text, re.M | re.S)
            x = parse_podfile(m.group(1)) if m else None
            if x and not podfile:
                podfile = x
                found.append("Podfile")
            if not re.search(r"^### (Error|Command)", text, re.M):
                inputs.append({"file": os.path.basename(p), "found": ", ".join(found) or "nothing recognised"})
                continue
            # a CocoaPods crash report: read the error, without the Podfile text in it
            text = re.sub(r"^### Podfile\s*\n.*?(?=^### |\Z)", "", text, flags=re.M | re.S)
            x = parse_pod_output(text)
            if x:
                pod = merge_output(pod, x)
                found.append("pod/Xcode output")
            inputs.append({"file": os.path.basename(p), "found": ", ".join(found) or "nothing recognised"})
            continue
        x = parse_lock(text)
        if x:
            lock = x
            found.append("Podfile.lock")
        else:
            x = parse_podfile(text)
            if x:
                podfile = x
                found.append("Podfile")
            else:
                e = parse_env(text)
                if e:
                    env.update(e)
                    found.append("versions")
                x = parse_pod_output(text)
                if x:
                    pod = merge_output(pod, x)
                    found.append("pod/Xcode output")
        inputs.append({"file": os.path.basename(p), "found": ", ".join(found) or "nothing recognised"})
    if not (pod or podfile):
        print("Nothing recognised in %s. Pass the output of `pod install` (or the failing Xcode/flutter/"
              "react-native build), and the Podfile / Podfile.lock if you have them." %
              ", ".join(os.path.basename(p) for p in args.files))
        return 2
    res = analyze(pod, podfile, lock, env or None)
    res["inputs"] = inputs
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
