#!/usr/bin/env python3
"""Explain a failed `flutter pub get` / `dart pub get` and say exactly what to change.

Pass the saved pub output, and if you have them pubspec.yaml, pubspec.lock and the output of
`flutter --version`. Files are recognised by content.

Usage:
  pub_doctor.py pub_output.txt pubspec.yaml pubspec.lock [--dart 3.2.3] [--flutter 3.16.9] [--json]
Exit codes: 0 nothing to fix, 1 problems found, 2 nothing recognised.
"""
import argparse
import difflib
import json
import os
import re
import sys
from collections import OrderedDict

VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
CTOK = re.compile(r"^(any|\^\d\S*|[<>]=?\d\S*|\d+\.\d+\.\d+\S*)$")
SOURCES = ("sdk", "path", "git", "hosted")

# Flutter stable release -> bundled Dart (first release of each Dart minor).
FLUTTER_DART = [("3.10", "3.0"), ("3.13", "3.1"), ("3.16", "3.2"), ("3.19", "3.3"), ("3.22", "3.4"),
                ("3.24", "3.5"), ("3.27", "3.6"), ("3.29", "3.7"), ("3.32", "3.8"), ("3.35", "3.9")]
SDK_PACKAGES = ("flutter", "flutter_test", "flutter_localizations", "flutter_driver", "flutter_web_plugins",
                "integration_test", "sky_engine", "flutter_goldens")
POPULAR = """provider riverpod flutter_riverpod hooks_riverpod bloc flutter_bloc get get_it injectable dio http
shared_preferences path_provider sqflite hive hive_flutter isar drift firebase_core firebase_auth cloud_firestore
firebase_messaging firebase_storage firebase_analytics firebase_crashlytics google_sign_in url_launcher
image_picker camera geolocator google_maps_flutter permission_handler connectivity_plus device_info_plus
package_info_plus intl flutter_localizations cached_network_image flutter_svg go_router auto_route
json_annotation json_serializable build_runner freezed freezed_annotation equatable flutter_lints lints
mockito mocktail flutter_launcher_icons flutter_native_splash flutter_dotenv logger uuid collection
flutter_secure_storage local_auth webview_flutter video_player audioplayers just_audio share_plus
file_picker open_filex printing pdf syncfusion_flutter_pdfviewer mobile_scanner qr_flutter qr_code_scanner
flutter_local_notifications onesignal_flutter lottie shimmer carousel_slider fl_chart syncfusion_flutter_charts
flutter_screenutil google_fonts flutter_animate animations rxdart dartz fpdart retrofit chopper graphql_flutter
web_socket_channel socket_io_client sentry_flutter flutter_blue_plus esc_pos_utils blue_thermal_printer
in_app_purchase google_mobile_ads flutter_staggered_grid_view pull_to_refresh infinite_scroll_pagination
easy_localization flutter_form_builder form_builder_validators image_cropper flutter_image_compress
path crypto convert async meta args yaml xml csv excel archive file""".split()


# ------------------------------------------------------------------ versions and constraints

def vkey(text):
    m = VER_RE.match(text)
    if not m:
        raise ValueError(text)
    pre = m.group(4)
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")) if pre else ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, parts)


def next_breaking(k):
    if k[0] == 0:
        return (0, k[1] + 1, 0, 0, ())
    return (k[0] + 1, 0, 0, 0, ())


def parse_constraint(text):
    """Return a list of intervals (lo, lo_inclusive, hi, hi_inclusive); None bounds are open."""
    text = (text or "").strip().strip("'\"")
    if text in ("", "any"):
        return [(None, False, None, False)]
    out = []
    for part in re.split(r"\s+or\s+", text):
        part = part.strip()
        if part.startswith("^"):
            lo = vkey(part[1:])
            out.append((lo, True, next_breaking(lo), False))
        elif VER_RE.match(part):
            k = vkey(part)
            out.append((k, True, k, True))
        else:
            lo = hi = None
            lo_i = hi_i = False
            for tok in part.split():
                m = re.match(r"^(>=|<=|>|<)(.+)$", tok)
                if not m:
                    raise ValueError(part)
                k = vkey(m.group(2))
                if m.group(1) in (">=", ">"):
                    lo, lo_i = k, m.group(1) == ">="
                else:
                    hi_i = m.group(1) == "<="
                    hi = k if hi_i or k[3] == 0 else k[:3] + (0, ())
            out.append((lo, lo_i, hi, hi_i))
    return out


def intersect(a, b):
    lo, lo_i = a[0], a[1]
    if b[0] is not None and (lo is None or b[0] > lo or (b[0] == lo and not b[1])):
        lo, lo_i = b[0], b[1]
    hi, hi_i = a[2], a[3]
    if b[2] is not None and (hi is None or b[2] < hi or (b[2] == hi and not b[3])):
        hi, hi_i = b[2], b[3]
    if lo is not None and hi is not None and (lo > hi or (lo == hi and not (lo_i and hi_i))):
        return None
    return (lo, lo_i, hi, hi_i)


def overlaps(c1, c2):
    try:
        i1, i2 = parse_constraint(c1), parse_constraint(c2)
    except ValueError:
        return True
    return any(intersect(a, b) for a in i1 for b in i2)


def allows(c, version):
    try:
        k = vkey(version)
        return any(intersect(i, (k, True, k, True)) for i in parse_constraint(c))
    except ValueError:
        return True


def lower(c):
    try:
        los = [i[0] for i in parse_constraint(c)]
    except ValueError:
        return None
    return None if any(lo is None for lo in los) else min(los)


def ktext(k):
    return "%d.%d.%d" % k[:3]


def caret_for(c):
    """A caret constraint a developer would write for constraint c, or c itself."""
    c = c.strip()
    if VER_RE.match(c):
        return "^" + c
    return c if c.startswith("^") or c == "any" else "'%s'" % c


def flutter_for_dart(dart_min):
    for fl, d in FLUTTER_DART:
        if vkey(d + ".0") >= dart_min:
            return fl
    return None


# ------------------------------------------------------------------ pub output

def parse_spec(toks, i):
    every = False
    if toks[i:i + 3] == ["every", "version", "of"]:
        every = True
        i += 3
    if i >= len(toks) or not NAME_RE.match(toks[i]):
        return None, i
    spec = {"name": toks[i], "source": "hosted", "constraint": "", "every": every}
    i += 1
    if i + 1 < len(toks) and toks[i] == "from" and toks[i + 1] in SOURCES:
        spec["source"] = toks[i + 1]
        i += 2
    cons = []
    while i < len(toks):
        if CTOK.match(toks[i]):
            cons.append(toks[i])
            i += 1
        elif toks[i] == "or" and cons and i + 1 < len(toks) and CTOK.match(toks[i + 1]):
            cons.append("or")
            i += 1
        else:
            break
    spec["constraint"] = " ".join(cons)
    return spec, i


def take_constraint(toks, i):
    cons = []
    while i < len(toks) and (CTOK.match(toks[i]) or (toks[i] == "or" and cons)):
        cons.append(toks[i])
        i += 1
    return " ".join(cons), i


def take_paren(toks, i):
    words = []
    depth = 0
    while i < len(toks):
        words.append(toks[i])
        depth += toks[i].count("(") - toks[i].count(")")
        i += 1
        if depth <= 0:
            break
    return " ".join(words)[1:-1], i


def parse_tails(toks, i, spec, facts):
    while i < len(toks) and toks[i] == "which":
        rest = toks[i + 1:i + 5]
        if rest[:2] == ["depends", "on"]:
            nxt, j = parse_spec(toks, i + 3)
            if nxt is None:
                return i + 3
            facts.append({"type": "dep", "from": spec, "to": nxt})
            spec, i = nxt, j
        elif rest[:3] == ["requires", "SDK", "version"] or rest[:4] == ["requires", "Flutter", "SDK", "version"]:
            kind = "flutter" if rest[1] == "Flutter" else "dart"
            c, i = take_constraint(toks, i + (5 if kind == "flutter" else 4))
            facts.append({"type": "sdk", "who": spec, "sdk": kind, "constraint": c})
        elif rest[:4] == ["doesn't", "match", "any", "versions"]:
            facts.append({"type": "nover", "who": spec})
            i += 5
        elif rest[:2] == ["doesn't", "exist"]:
            i += 3
            why = ""
            if i < len(toks) and toks[i].startswith("("):
                why, i = take_paren(toks, i)
            facts.append({"type": "notfound", "who": spec, "why": why})
        else:
            return i + 1
    return i


def parse_premise(text):
    toks = [t for t in text.split() if not re.match(r"^\(\d+\)$", t)]
    facts = []
    i = 0
    while i < len(toks):
        start = i
        if toks[i:i + 3] == ["no", "versions", "of"] and i + 3 < len(toks):
            name = toks[i + 3]
            i += 4
            if i < len(toks) and toks[i] == "match":
                c, i = take_constraint(toks, i + 1)
                facts.append({"type": "nomatch", "name": name, "constraint": c})
        else:
            subj, i = parse_spec(toks, i)
            if subj is not None:
                rest = toks[i:i + 4]
                if rest[:3] == ["depends", "on", "both"]:
                    a, i = parse_spec(toks, i + 3)
                    if a is not None:
                        facts.append({"type": "dep", "from": subj, "to": a})
                        i = parse_tails(toks, i, a, facts)
                        if i < len(toks) and toks[i] == "and":
                            b, i = parse_spec(toks, i + 1)
                            if b is not None:
                                facts.append({"type": "dep", "from": subj, "to": b})
                                i = parse_tails(toks, i, b, facts)
                elif rest[:2] == ["depends", "on"]:
                    a, i = parse_spec(toks, i + 2)
                    if a is not None:
                        facts.append({"type": "dep", "from": subj, "to": a})
                        i = parse_tails(toks, i, a, facts)
                elif rest[:3] == ["requires", "SDK", "version"] or rest[:4] == ["requires", "Flutter", "SDK",
                                                                                 "version"]:
                    kind = "flutter" if rest[1] == "Flutter" else "dart"
                    c, i = take_constraint(toks, i + (4 if kind == "flutter" else 3))
                    facts.append({"type": "sdk", "who": subj, "sdk": kind, "constraint": c})
                elif rest[:2] == ["doesn't", "exist"]:
                    i += 2
                    why = ""
                    if i < len(toks) and toks[i].startswith("("):
                        why, i = take_paren(toks, i)
                    facts.append({"type": "notfound", "who": subj, "why": why})
        while i < len(toks) and toks[i] != "and":
            i += 1
        i += 1
        if i <= start:
            i = start + 1
    return facts


def parse_pub_output(text):
    lines = [ln.rstrip() for ln in text.splitlines()]
    res = {"derivation": [], "facts": [], "pins": [], "dart": None, "flutter": None, "suggestions": [],
           "errors": [], "root": None, "failed": False}
    seen = False
    in_sugg = False
    for ln in lines:
        s = ln.strip()
        m = re.match(r"^The current (Dart|Flutter) SDK version is (\S+?)\.?$", s)
        if m:
            res[m.group(1).lower()] = m.group(2)
            seen = True
            continue
        m = re.match(r"^Note: (\S+) is pinned to version (\S+) by (\S+) from the flutter SDK\.?$", s)
        if m:
            res["pins"].append({"name": m.group(1), "version": m.group(2), "by": m.group(3)})
            seen = True
            continue
        m = re.match(r"^(?:(?:So|Thus),\s+|And\s+)?because\s+(.*)$", s, re.I)
        if m:
            seen = True
            body = re.sub(r"\s*\(\d+\)\s*$", "", m.group(1)).rstrip(".")
            premise, sep, conclusion = body.rpartition(", ")
            if not sep:
                premise, conclusion = body, ""
            res["derivation"].append({"line": s, "conclusion": conclusion})
            facts = parse_premise(premise)
            res["facts"].extend(facts)
            if conclusion.startswith("version solving failed"):
                res["failed"] = True
                for f in facts:
                    who = f.get("from") or f.get("who")
                    if who and not who["every"] and not who["constraint"] and who["source"] == "hosted":
                        res["root"] = who["name"]
                        break
            in_sugg = False
            continue
        if re.match(r"^You can try (the following suggestion|one of the following suggestions)", s):
            in_sugg = True
            continue
        if in_sugg and s.startswith("* "):
            res["suggestions"].append(s[2:])
            continue
        in_sugg = False
        m = re.match(r'^The lower bound of "sdk: \'([^\']+)\'" must be (\S+) or higher to enable null safety', s)
        if m:
            res["errors"].append({"kind": "null_safety", "text": s, "constraint": m.group(1)})
            seen = True
            continue
        for pat, kind in ((r"^Error on line (\d+), column (\d+) of (\S*pubspec\.yaml)", "yaml"),
                          (r"^Could not find a file named \"pubspec\.yaml\"", "no_pubspec"),
                          (r"(Got socket error|SocketException|Connection (closed|refused|reset)|"
                           r"server unavailable|Failed host lookup|HandshakeException|CERTIFICATE_VERIFY_FAILED)",
                           "network"),
                          (r"^Git error\.|^Git is unavailable|fatal: (repository|could not read)", "git"),
                          (r"^(pub get failed|Failed to update packages)", "failed"),
                          (r"^Error: .*(pubspec|dependency|dependencies)", "other")):
            if re.search(pat, s):
                if kind == "failed":
                    res["failed"] = True
                else:
                    res["errors"].append({"kind": kind, "text": s})
                seen = True
                break
        if "version solving failed" in s or s.startswith("Resolving dependencies"):
            seen = True
    return res if seen else None


# ------------------------------------------------------------------ pubspec.yaml and pubspec.lock

def strip_comment(v):
    out, q = [], None
    for i, ch in enumerate(v):
        if q:
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == "#" and (i == 0 or v[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).strip()


def unq(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        return v[1:-1]
    return v


def parse_pubspec(text):
    if not re.search(r"^name:\s*\S", text, re.M) or not re.search(r"^(dependencies|environment):", text, re.M):
        return None
    ps = {"name": None, "sdk": None, "flutter": None, "sdk_line": None, "sections": OrderedDict()}
    top = None
    cur = None
    child_indent = None
    sub = None
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = strip_comment(raw.strip())
        key, sep, val = line.partition(":")
        if not sep:
            continue
        key, val = unq(key), val.strip()
        if indent == 0:
            top, cur, child_indent, sub = key, None, None, None
            if key == "name":
                ps["name"] = unq(val)
            if key in ("dependencies", "dev_dependencies", "dependency_overrides"):
                ps["sections"].setdefault(key, OrderedDict())
            continue
        if top == "environment":
            if key == "sdk":
                ps["sdk"], ps["sdk_line"] = unq(val), n
            elif key == "flutter":
                ps["flutter"] = unq(val)
            continue
        if top not in ("dependencies", "dev_dependencies", "dependency_overrides"):
            continue
        if child_indent is None:
            child_indent = indent
        if indent == child_indent:
            cur = {"name": key, "line": n, "constraint": unq(val) if val else "", "source": "hosted",
                   "detail": ""}
            ps["sections"][top][key] = cur
            sub = None
            continue
        if cur is None:
            continue
        if key in ("sdk", "path", "git", "hosted"):
            cur["source"] = key
            cur["detail"] = unq(val)
            sub = key
        elif key == "version":
            cur["constraint"] = unq(val)
        elif sub == "git" and key in ("url", "ref", "path"):
            cur["git_" + key] = unq(val)
            if key == "url":
                cur["detail"] = unq(val)
        elif sub == "hosted" and key in ("url", "name"):
            cur["detail"] = unq(val) if key == "url" else cur["detail"]
    return ps


def parse_lock(text):
    if not re.search(r"^packages:", text, re.M) or not re.search(r"^sdks:", text, re.M):
        return None
    lock = {"packages": OrderedDict(), "sdks": {}}
    top, cur = None, None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        key, sep, val = raw.strip().partition(":")
        if indent == 0:
            top = key
            continue
        if top == "sdks" and indent == 2:
            lock["sdks"][key] = unq(val)
        elif top == "packages":
            if indent == 2:
                cur = lock["packages"].setdefault(key, {"version": None, "source": None, "dependency": None})
            elif indent == 4 and cur is not None and key in ("version", "source", "dependency"):
                cur[key] = unq(val)
    return lock


def parse_versions(text):
    out = {}
    m = re.search(r"^Flutter (\d+\.\d+\.\d+)", text, re.M)
    if m:
        out["flutter"] = m.group(1)
    m = re.search(r"\bDart (?:SDK version: )?(\d+\.\d+\.\d+)", text)
    if m and (out or text.lstrip().startswith("Dart SDK version")):
        out["dart"] = m.group(1)
    return out or None


# ------------------------------------------------------------------ analysis

class Report(object):
    def __init__(self):
        self.items = []

    def add(self, kind, severity, title, detail, fix, evidence=None):
        self.items.append({"kind": kind, "severity": severity, "title": title, "detail": detail,
                           "fix": list(fix) if isinstance(fix, (list, tuple)) else ([fix] if fix else []),
                           "evidence": list(evidence or [])})

    def sorted(self):
        order = {"error": 0, "warning": 1, "info": 2}
        return sorted(self.items, key=lambda f: order[f["severity"]])


def spec_text(s):
    out = ("every version of " if s.get("every") else "") + s["name"]
    if s["source"] != "hosted":
        out += " from " + s["source"]
    if s["constraint"]:
        out += " " + s["constraint"]
    return out


def where(ps, name):
    if not ps:
        return None
    for sec, deps in ps["sections"].items():
        if name in deps:
            return sec, deps[name]
    return None


def at_line(ps, name):
    w = where(ps, name)
    return " (line %d, under %s)" % (w[1]["line"], w[0]) if w else ""


class Ctx(object):
    def __init__(self, pub, ps, lock, dart, flutter):
        self.pub, self.ps, self.lock = pub, ps, lock
        self.dart, self.flutter = dart, flutter
        self.roots = set(n for n in ((ps or {}).get("name"), (pub or {}).get("root")) if n)
        self.root = (pub or {}).get("root") or (ps or {}).get("name")

    def is_root(self, name):
        return name in self.roots

    def is_sdk(self, spec):
        return spec["source"] == "sdk" or spec["name"] in SDK_PACKAGES

    def direct(self, name):
        if where(self.ps, name):
            return True
        return any(f["type"] == "dep" and self.is_root(f["from"]["name"]) and f["to"]["name"] == name
                   for f in (self.pub or {}).get("facts", []))

    def locked(self, name):
        if self.lock and name in self.lock["packages"]:
            return self.lock["packages"][name].get("version")
        return None


def collect_requirements(ctx):
    reqs = OrderedDict()
    for f in ctx.pub["facts"]:
        if f["type"] != "dep":
            continue
        to = f["to"]
        if not to["constraint"] and to["source"] != "hosted":
            continue
        r = {"by": f["from"]["name"], "by_range": f["from"]["constraint"], "by_every": f["from"]["every"],
             "by_sdk": ctx.is_sdk(f["from"]), "by_root": ctx.is_root(f["from"]["name"]),
             "constraint": to["constraint"] or "any"}
        lst = reqs.setdefault(to["name"], [])
        if not any(x["by"] == r["by"] and x["constraint"] == r["constraint"] for x in lst):
            lst.append(r)
    for p in ctx.pub["pins"]:
        lst = reqs.setdefault(p["name"], [])
        if not any(x["by"] == p["by"] for x in lst):
            lst.append({"by": p["by"], "by_range": "", "by_every": True, "by_sdk": True, "by_root": False,
                        "constraint": p["version"]})
    if ctx.ps and ctx.root:
        for name in list(reqs):
            w = where(ctx.ps, name)
            if w and w[0] != "dependency_overrides" and w[1]["constraint"] and not any(
                    x["by_root"] for x in reqs[name]):
                reqs[name].append({"by": ctx.ps["name"], "by_range": "", "by_every": False, "by_sdk": False,
                                   "by_root": True, "constraint": w[1]["constraint"]})
    return reqs


def who(r):
    if r["by_root"]:
        return "your pubspec"
    if r["by_sdk"]:
        return "%s (from the Flutter SDK)" % r["by"]
    if r["by_every"] or not r["by_range"]:
        return "every version of %s" % r["by"]
    return "%s %s" % (r["by"], r["by_range"])


def range_floor(r):
    k = lower(r["by_range"]) if r["by_range"] else None
    return ktext(k) if k else None


def advise_conflict(ctx, pkg, a, b, rep):
    # Put the side that cannot move (SDK, then the other package) in `fixed`, the side to change in `move`.
    if b["by_sdk"] and not a["by_sdk"]:
        a, b = b, a
    elif a["by_root"] and not b["by_root"]:
        a, b = b, a
    fixed, move = a, b
    keep = move["constraint"]
    lines = ["%s needs %s %s" % (who(fixed), pkg, fixed["constraint"]),
             "%s needs %s %s" % (who(move), pkg, move["constraint"])]
    loc = ctx.locked(pkg)
    if loc:
        lines.append("pubspec.lock currently has %s %s" % (pkg, loc))
    fixes = []
    title = "%s: %s and %s want versions that do not overlap" % (pkg, fixed["by"], move["by"])
    if fixed["by_sdk"] and move["by_root"]:
        title = "%s is pinned by the Flutter SDK, your pubspec asks for another version" % pkg
        fixes.append("Change the constraint on %s in pubspec.yaml%s to %s, which matches what %s pins. "
                     "Or `%s: any` so it always follows the SDK." % (pkg, at_line(ctx.ps, pkg),
                                                                     caret_for(fixed["constraint"]), fixed["by"], pkg))
        fixes.append("If you really need %s %s, use the Flutter version that pins it instead "
                     "(each Flutter release pins one version)." % (pkg, move["constraint"]))
    elif fixed["by_sdk"]:
        title = "%s pins %s %s, but %s needs %s" % (fixed["by"], pkg, fixed["constraint"], move["by"],
                                                    move["constraint"])
        floor = range_floor(move)
        f_low, m_low = lower(fixed["constraint"]), lower(move["constraint"])
        if floor and m_low and f_low and m_low > f_low:
            fixes.append("%s from %s on is newer than your Flutter SDK. Keep %s below %s: in pubspec.yaml%s set "
                         "`%s: '<%s'` (or the last ^ range below it), then run `flutter pub get`." % (
                             move["by"], floor, move["by"], floor, at_line(ctx.ps, move["by"]), move["by"], floor))
            fixes.append("Or upgrade Flutter to a release whose SDK packages accept %s %s." % (
                pkg, move["constraint"]))
        else:
            fixes.append("Upgrade %s to a release that accepts %s %s (`flutter pub upgrade --major-versions %s`), "
                         "or use the Flutter version it was built for." % (move["by"], pkg, fixed["constraint"],
                                                                           move["by"]))
    elif move["by_root"]:
        title = "Your pubspec asks %s %s, but %s needs %s" % (pkg, move["constraint"], fixed["by"],
                                                               fixed["constraint"])
        r_low, f_low = lower(move["constraint"]), lower(fixed["constraint"])
        if r_low is not None and f_low is not None and r_low < f_low:
            fixes.append("Raise %s in pubspec.yaml%s to %s (check its changelog for breaking changes)." % (
                pkg, at_line(ctx.ps, pkg), caret_for(fixed["constraint"])))
        else:
            fixes.append("Upgrade %s to a release that accepts %s %s (`flutter pub upgrade --major-versions %s`)."
                         % (fixed["by"], pkg, move["constraint"], fixed["by"]))
            floor = range_floor(fixed)
            fixes.append("Or lower %s in pubspec.yaml%s to %s%s." % (
                pkg, at_line(ctx.ps, pkg), caret_for(fixed["constraint"]),
                "" if not floor else ", or keep %s below %s" % (fixed["by"], floor)))
        fixes.append("If your code never imports package:%s/ directly, remove it from pubspec.yaml and let %s "
                     "choose the version." % (pkg, fixed["by"]))
        keep = move["constraint"]
    else:
        lo_a, lo_b = lower(a["constraint"]), lower(b["constraint"])
        old, new = (a, b) if (lo_a is not None and lo_b is not None and lo_a < lo_b) else (b, a)
        keep = new["constraint"]
        title = "%s: %s and %s need different major versions" % (pkg, old["by"], new["by"])
        hint = ""
        if ctx.direct(old["by"]):
            hint = " Raise its constraint in pubspec.yaml%s." % at_line(ctx.ps, old["by"])
        fixes.append("%s is behind: upgrade it to a release that uses %s %s "
                     "(`flutter pub upgrade --major-versions %s`).%s" % (old["by"], pkg, new["constraint"], old["by"],
                                                                        hint))
        floor = range_floor(new)
        if floor:
            fixes.append("Or keep %s below %s (`%s: '<%s'`) until %s catches up." % (new["by"], floor, new["by"],
                                                                                    floor, old["by"]))
    fixes.append("Last resort: `dependency_overrides:` with `%s: %s` forces that version for everyone. It can "
                 "break the package that asked for the other range at runtime; remove it once the real fix is "
                 "in." % (pkg, caret_for(keep)))
    rep.add("conflict", "error", title, "; ".join(lines) + ".", fixes,
            [d["line"] for d in ctx.pub["derivation"] if re.search(r"\b%s\b" % re.escape(pkg), d["line"])][:3])


def advise_sdk(ctx, f, rep):
    kind = f["sdk"]
    cur = ctx.dart if kind == "dart" else ctx.flutter
    label = "Dart" if kind == "dart" else "Flutter"
    c = f["constraint"]
    who_ = f["who"]
    if cur and allows(c, cur):
        return
    ev = [d["line"] for d in ctx.pub["derivation"] if "SDK version " + c in d["line"]][:2]
    if ctx.is_root(who_["name"]):
        lo = lower(c)
        upper_two = re.search(r"<\s*3\.0\.0", c)
        if upper_two and (cur is None or vkey(cur) >= vkey("3.0.0")):
            rep.add("sdk_root_dart2", "error", "Your pubspec only allows Dart 2 (%s)" % c,
                    "Dart 3 runs only null-safe code, and environment sdk %s excludes it%s." % (
                        c, " (you have %s)" % cur if cur else ""),
                    ["Migrate the app to null safety if it is not yet (dart migrate exists only up to Dart "
                     "2.19), then set `sdk: '>=3.0.0 <4.0.0'` under environment%s." % (
                         " (pubspec.yaml line %d)" % ctx.ps["sdk_line"] if ctx.ps and ctx.ps["sdk_line"] else ""),
                     "Then run `flutter pub upgrade --major-versions` to move dependencies to null-safe releases."],
                    ev)
        else:
            rep.add("sdk_root", "error", "Your pubspec needs %s %s%s" % (label, c, ", you have " + cur if cur else ""),
                    "The environment constraint in pubspec.yaml excludes the SDK you are running.",
                    ["Use a %s within %s%s, or widen the environment constraint if the code works on yours." % (
                        label, c, (" (Flutter %s or later ships Dart %s)" % (flutter_for_dart(lo), ktext(lo)))
                        if kind == "dart" and lo and flutter_for_dart(lo) else "")], ev)
        return
    lo = lower(c)
    floor = ktext(lower(who_["constraint"])) if who_["constraint"] and lower(who_["constraint"]) else None
    fixes = []
    if lo and kind == "dart" and flutter_for_dart(lo):
        fixes.append("Upgrade Flutter: Dart %s ships with Flutter %s and later (`flutter upgrade`)." % (
            ktext(lo), flutter_for_dart(lo)))
    else:
        fixes.append("Upgrade %s to a version within %s (`flutter upgrade`)." % (label, c))
    if floor:
        fixes.append("Or stay on your SDK and keep %s below %s: `%s: '<%s'` in pubspec.yaml%s." % (
            who_["name"], floor, who_["name"], floor, at_line(ctx.ps, who_["name"])))
    sugg = [s for s in ctx.pub["suggestions"] if who_["name"] in s and "downgrad" in s.lower()]
    if sugg:
        fixes.append("Pub's own suggestion: " + sugg[0])
    rep.add("sdk_package", "error", "%s needs %s %s%s" % (spec_text(who_), label, c,
                                                            ", you have " + cur if cur else ""),
            "This release range of %s was published for a newer %s than the one you run." % (who_["name"], label),
            fixes, ev)


def advise_missing(ctx, f, rep):
    spec = f["who"] if f["type"] != "nomatch" else {"name": f["name"], "source": "hosted",
                                                     "constraint": f["constraint"], "every": False}
    name = spec["name"]
    ev = [d["line"] for d in ctx.pub["derivation"] if re.search(r"\b%s\b" % re.escape(name), d["line"])][:2]
    if f["type"] == "notfound":
        why = f.get("why", "")
        if spec["source"] == "path":
            w = where(ctx.ps, name)
            path = w[1]["detail"] if w else ""
            m = re.search(r'at "([^"]+)"', why)
            path = path or (m.group(1) if m else "")
            rep.add("path_missing", "error", "Path dependency %s not found%s" % (name, " at " + path if path else ""),
                    "Pub looks for a pubspec.yaml whose name is %s in that folder, relative to your pubspec.yaml. %s"
                    % (name, why), ["Check the folder exists on this machine (CI checkouts often miss sibling "
                                    "repositories), the path is relative to the app's pubspec.yaml, and the "
                                    "package's own pubspec.yaml says `name: %s`." % name], ev)
        elif spec["source"] == "git":
            rep.add("git_missing", "error", "Git dependency %s could not be fetched" % name, why,
                    ["Check the url and ref in pubspec.yaml%s, that git is installed, and that this machine can "
                     "authenticate to the repository (CI needs a deploy key or token)." % at_line(ctx.ps, name),
                     "If the package lives in a subfolder of the repository, add `path:` under `git:`."], ev)
        else:
            close = difflib.get_close_matches(name, [p for p in POPULAR if p != name], n=2, cutoff=0.8)
            fixes = []
            if close:
                fixes.append("Did you mean %s? Fix the name in pubspec.yaml%s." % (" or ".join(close),
                                                                                   at_line(ctx.ps, name)))
            fixes.append("If it is a private package, declare where it lives: `hosted: <your server url>` with "
                         "`version:`, and add a token with `dart pub token add <server url>`.")
            fixes.append("If it was discontinued or renamed, check the package page for the replacement.")
            rep.add("not_found", "error", "Package %s does not exist on the server" % name, why, fixes, ev)
    else:
        loc = ctx.locked(name)
        fixes = ["The constraint %s matches no published version: often a typo in the major version or a release "
                 "that is not out yet." % spec["constraint"]]
        if loc:
            fixes.append("pubspec.lock has %s %s; `%s: ^%s` is a constraint that exists." % (name, loc, name, loc))
        fixes.append("`flutter pub add %s` writes a constraint for the newest version your SDK can use." % name)
        rep.add("no_versions", "error", "No version of %s matches %s" % (name, spec["constraint"]),
                "Pub found the package but none of its versions fits the constraint in pubspec.yaml%s." % at_line(
                    ctx.ps, name), fixes, ev)


def check_pubspec(ctx, rep):
    ps = ctx.ps
    if not ps["sdk"]:
        rep.add("no_sdk", "error", "pubspec.yaml has no environment sdk constraint",
                "Pub refuses to resolve without one.", ["Add `environment:` with `sdk: '>=3.0.0 <4.0.0'` (or "
                                                        "your minimum Dart)."])
    else:
        lo = lower(ps["sdk"])
        if lo is not None and lo < vkey("2.12.0") and not any(i["kind"] == "sdk_root_dart2" for i in rep.items):
            rep.add("sdk_pre_null_safety", "warning", "environment sdk %s starts before null safety" % ps["sdk"],
                    "Dart 3 refuses packages whose lower bound is below 2.12.0.",
                    ["Migrate to null safety and set the lower bound to 2.12.0 or higher (3.0.0 for Dart 3)."])
    overrides = ps["sections"].get("dependency_overrides") or {}
    if overrides:
        rep.add("overrides", "warning", "dependency_overrides in use: %s" % ", ".join(overrides),
                "Overrides force a version for every package and hide conflicts; they are often left behind "
                "after the real fix.", ["Remove each override and run `flutter pub get`; keep it only if pub "
                                        "still fails and you have checked the forced version works."],
                ["%s: %s (line %d)" % (k, v["constraint"] or v["source"], v["line"]) for k, v in overrides.items()])
    deps = ps["sections"].get("dependencies") or {}
    dev = ps["sections"].get("dev_dependencies") or {}
    both = [n for n in deps if n in dev]
    if both:
        rep.add("dup_dev", "warning", "Listed in both dependencies and dev_dependencies: %s" % ", ".join(both),
                "Pub uses one entry and the other is misleading; if the constraints differ it reports a conflict.",
                ["Keep it only under dependencies if app code imports it; otherwise only under dev_dependencies."])
    anys = [n for n, d in list(deps.items()) + list(dev.items()) if d["source"] == "hosted" and
            d["constraint"] in ("", "any") and n not in SDK_PACKAGES]
    if anys:
        rep.add("any", "info", "No version constraint: %s" % ", ".join(anys),
                "Without a constraint, pub picks whatever fits; a later `pub upgrade` can jump a major version.",
                ["`flutter pub add <name>` writes a ^ constraint for the version you have now."],
                ["%s (line %d)" % (n, (deps.get(n) or dev.get(n))["line"]) for n in anys])
    exact = [n for n, d in deps.items() if d["source"] == "hosted" and VER_RE.match(d["constraint"] or "")]
    if exact:
        rep.add("exact_pins", "info", "Pinned to one exact version: %s" % ", ".join(exact),
                "An exact pin leaves pub no room when another package needs a newer patch release.",
                ["Use ^ constraints unless you pinned on purpose (and note why in a comment)."],
                ["%s: %s (line %d)" % (n, deps[n]["constraint"], deps[n]["line"]) for n in exact])
    nogitref = [n for n, d in deps.items() if d["source"] == "git" and not d.get("git_ref")]
    if nogitref:
        rep.add("git_no_ref", "info", "Git dependency without ref: %s" % ", ".join(nogitref),
                "Without ref pub takes the default branch, so a new commit there changes your build.",
                ["Add `ref:` with a tag or commit under `git:`."])


def analyze(pub, ps, lock, dart=None, flutter=None):
    rep = Report()
    if pub:
        dart = dart or pub.get("dart")
        flutter = flutter or pub.get("flutter")
    ctx = Ctx(pub, ps, lock, dart, flutter)
    out = {"root": ctx.root, "dart": dart, "flutter": flutter, "requirements": {}, "derivation": [],
           "suggestions": [], "inputs": []}
    if pub:
        reqs = collect_requirements(ctx)
        out["requirements"] = reqs
        out["derivation"] = [d["line"] for d in pub["derivation"]]
        out["suggestions"] = pub["suggestions"]
        done = set()
        for pkg, lst in reqs.items():
            pairs = [(a, b) for i, a in enumerate(lst) for b in lst[i + 1:]
                     if a["by"] != b["by"] and not overlaps(a["constraint"], b["constraint"])]
            if pairs:
                pairs.sort(key=lambda p: -(p[0]["by_sdk"] or p[1]["by_sdk"]) * 2 - (p[0]["by_root"] or
                                                                                  p[1]["by_root"]))
                advise_conflict(ctx, pkg, pairs[0][0], pairs[0][1], rep)
                done.add(pkg)
        for f in pub["facts"]:
            if f["type"] == "sdk":
                advise_sdk(ctx, f, rep)
            elif f["type"] in ("notfound", "nover"):
                advise_missing(ctx, f, rep)
        for e in pub["errors"]:
            if e["kind"] == "null_safety" and not any(i["kind"] == "sdk_root_dart2" for i in rep.items):
                rep.add("sdk_root_dart2", "error", "Your pubspec's SDK constraint predates null safety",
                        e["text"], ["Migrate to null safety, then set `sdk: '>=3.0.0 <4.0.0'`."], [e["text"]])
            elif e["kind"] == "yaml":
                rep.add("yaml", "error", "pubspec.yaml is not valid YAML", e["text"],
                        ["Fix the line it names: usually indentation (two spaces per level, no tabs) or a "
                         "missing space after a colon."], [e["text"]])
            elif e["kind"] == "no_pubspec":
                rep.add("no_pubspec", "error", "No pubspec.yaml in this folder", e["text"],
                        ["Run the command from the app folder (the one with pubspec.yaml)."])
            elif e["kind"] == "network":
                if not any(i["kind"] == "network" for i in rep.items):
                    rep.add("network", "error", "Pub could not reach the package server", e["text"],
                            ["Check the connection, proxy (HTTPS_PROXY) and PUB_HOSTED_URL. Behind a company proxy "
                             "that replaces certificates, point the system at its CA. Mirrors such as a local "
                             "pub server need PUB_HOSTED_URL set."], [e["text"]])
            elif e["kind"] == "git":
                rep.add("git", "error", "Git failed while fetching a git dependency", e["text"],
                        ["Run the git command it shows by hand to see the real error (auth, missing ref)."],
                        [e["text"]])
        if pub["failed"] and not any(i["severity"] == "error" for i in rep.items):
            rep.add("unexplained", "warning", "Pub failed but the cause was not recognised",
                    "The output has no derivation the script understands.",
                    ["Run `flutter pub get -v` and pass the output, or read the last lines before the failure."])
    if ps:
        check_pubspec(ctx, rep)
    findings = rep.sorted()
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    if errors or warnings:
        first = (errors or warnings)[0]
        rest = len(errors) + len(warnings) - 1
        out["verdict"] = first["title"] + (" (and %d more problem%s)" % (rest, "s" if rest > 1 else "") if rest
                                           else "")
    else:
        out["verdict"] = "Nothing to fix" + (" in pubspec.yaml" if not pub else "")
    out["findings"] = findings
    return out


def to_markdown(res):
    out = ["# flutter pub get report", "", "**Verdict:** %s" % res["verdict"], ""]
    meta = []
    if res["root"]:
        meta.append("app `%s`" % res["root"])
    if res["flutter"]:
        meta.append("Flutter %s" % res["flutter"])
    if res["dart"]:
        meta.append("Dart %s" % res["dart"])
    out.append("Read: " + "; ".join("%s (%s)" % (i["file"], i["found"]) for i in res["inputs"]) + "." +
               (" " + ", ".join(meta) + "." if meta else ""))
    out.append("")
    if res["derivation"]:
        out += ["## What pub said", ""]
        for n, line in enumerate(res["derivation"], 1):
            out.append("%d. %s" % (n, line))
        out.append("")
    if res["findings"]:
        out += ["## Findings", ""]
        for n, f in enumerate(res["findings"], 1):
            out += ["### %d. %s (%s)" % (n, f["title"], f["severity"]), ""]
            if f["detail"]:
                out += [f["detail"], ""]
            if f["fix"]:
                out.append("**Fix:**")
                out.append("")
                for i, fx in enumerate(f["fix"], 1):
                    out.append("%d. %s" % (i, fx))
                out.append("")
            if f["evidence"]:
                out.append("Evidence:")
                out.append("")
                for e in f["evidence"]:
                    out.append("- `%s`" % e.replace("`", "'"))
                out.append("")
    rq = [(p, r) for p, lst in res["requirements"].items() for r in lst]
    if rq:
        out += ["## Who requires what", "", "| Package | Required by | Constraint |", "|---|---|---|"]
        for p, r in rq:
            out.append("| %s | %s | `%s` |" % (p, who(r), r["constraint"]))
        out.append("")
    if res["suggestions"]:
        out += ["## Pub's suggestions", ""] + ["- " + s for s in res["suggestions"]] + [""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain a failed flutter/dart pub get and say what to change.")
    ap.add_argument("files", nargs="+", help="pub output, pubspec.yaml, pubspec.lock, flutter --version output")
    ap.add_argument("--dart", help="Dart SDK version, if the output does not say it")
    ap.add_argument("--flutter", help="Flutter version, if the output does not say it")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    for v in (args.dart, args.flutter):
        if v and not VER_RE.match(v):
            print("Versions look like 3.2.3; got %s" % v)
            return 2
    pub = ps = lock = None
    vers = {}
    inputs = []
    for p in args.files:
        try:
            with open(p, "rb") as fh:
                text = fh.read().decode("utf-8", "replace").replace("\r", "")
        except (IOError, OSError) as e:
            print("Cannot read %s: %s" % (p, e))
            return 2
        found = []
        x = parse_pubspec(text)
        if x:
            ps = x
            found.append("pubspec.yaml")
        else:
            x = parse_lock(text)
            if x:
                lock = x
                found.append("pubspec.lock")
            else:
                x = parse_pub_output(text)
                if x:
                    if pub:
                        pub["derivation"] += x["derivation"]
                        pub["facts"] += x["facts"]
                        pub["pins"] += x["pins"]
                        pub["suggestions"] += x["suggestions"]
                        pub["errors"] += x["errors"]
                        pub["failed"] = pub["failed"] or x["failed"]
                        for k in ("dart", "flutter", "root"):
                            pub[k] = pub[k] or x[k]
                    else:
                        pub = x
                    found.append("pub output")
                v = parse_versions(text)
                if v:
                    vers.update(v)
                    found.append("SDK versions")
        inputs.append({"file": os.path.basename(p), "found": ", ".join(found) or "nothing recognised"})
    if not (pub or ps):
        print("Nothing recognised in %s. Pass the output of `flutter pub get` (or `dart pub get`), and "
              "pubspec.yaml / pubspec.lock if you have them." % ", ".join(os.path.basename(p) for p in args.files))
        return 2
    res = analyze(pub, ps, lock, args.dart or vers.get("dart"), args.flutter or vers.get("flutter"))
    res["inputs"] = inputs
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
