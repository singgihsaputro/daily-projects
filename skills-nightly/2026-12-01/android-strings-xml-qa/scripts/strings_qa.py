#!/usr/bin/env python3
"""Check an Android app's translations (res/values-*/strings.xml) against the default language.

Finds what crashes or breaks at runtime and what reviewers miss: format arguments
that don't match (%1$s vs %d -> IllegalFormatException), unescaped apostrophes
(aapt2 build error), plurals missing the quantities a language needs, translated
non-translatable strings, missing and extra keys, string-array length, HTML tags
that don't match, and empty or untranslated text.

Usage:
    python3 strings_qa.py RES_DIR [--base values] [--json] [--strict]

RES_DIR is a module's res/ folder (e.g. app/src/main/res). Standard library only;
reads the files and writes a report to stdout. Exit code 1 when an error is found
(warnings too with --strict).
"""
import argparse
import glob
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

# CLDR cardinal plural categories Android uses, per language (other is always required).
PLURALS = {
    "one_other": {"en", "de", "nl", "sv", "da", "nb", "no", "fi", "et", "it", "es", "pt", "ca", "fr", "el", "hu", "tr",
                  "bg", "hi", "bn", "ur", "sw", "af", "eu", "gl", "ka", "kk", "ky", "mn", "ne", "ta", "te", "ml",
                  "mr", "gu", "kn", "pa", "uz", "az", "sq", "hy", "am", "si", "fil", "tl", "fa", "zu", "is", "mk"},
    "other": {"id", "in", "ms", "ja", "ko", "zh", "th", "vi", "my", "km", "lo", "jv", "su", "yo", "ig"},
    "one_few_many_other": {"ru", "uk", "be", "pl", "lt", "cs", "sk"},
    "one_two_few_other": {"sl"},
    "one_few_other": {"hr", "sr", "bs", "ro", "mo"},
    "zero_one_other": {"lv"},
    "one_two_other": {"he", "iw"},
    "zero_one_two_few_many_other": {"ar"},
    "one_two_few_many_other": {"ga", "mt"},
    "zero_one_two_few_many_other_cy": {"cy"},
}
# CLDR 42+ adds "many" for large round numbers (1 000 000 de ...) in these; accept it, don't require it.
OPTIONAL = {lang: {"many"} for lang in ("fr", "es", "it", "pt", "ca")}
# Languages whose "one" also matches numbers other than 1 (21, 31, ... or 0): "one" must keep the number.
ONE_IS_NOT_ONLY_1 = {"ru", "uk", "be", "hr", "sr", "bs", "lt", "lv", "is", "mk", "fr", "pt", "hi", "bn", "fa",
                     "am", "zu", "gu", "kn", "si"}
REQUIRED = {}
for cats, langs in PLURALS.items():
    for lang in langs:
        REQUIRED[lang] = set(c for c in cats.replace("_cy", "").split("_"))

FORMAT = re.compile(r"%(?:(?P<pos>\d+)\$)?[-#+0,(]*\d*(?:\.\d+)?(?P<conv>[a-zA-Z%])")
TAG = re.compile(r"</?\s*([a-zA-Z][a-zA-Z0-9]*)[^>]*?/?>")
QUALIFIER = re.compile(r"^values-(?P<lang>[a-z]{2,3})(?:-r(?P<region>[A-Z]{2}))?$|^values-b\+(?P<bcp>[a-zA-Z0-9+]+)$")


def lang_of(folder):
    m = QUALIFIER.match(folder)
    if not m:
        return None
    if m.group("bcp"):
        return m.group("bcp").split("+")[0].lower()
    return m.group("lang")


def raw_text(el):
    """Inner XML of an element as written (keeps tags like <b> and <xliff:g>), without the outer tag."""
    parts = [el.text or ""]
    for child in el:
        parts.append(ET.tostring(child, encoding="unicode"))
    return "".join(parts)


def plain_text(el):
    return "".join(el.itertext())


def format_args(text):
    """Returns (list of (position or None, conversion class), set of issues)."""
    args, issues = [], set()
    for m in FORMAT.finditer(text):
        conv = m.group("conv")
        if conv in "%n":
            continue
        cls = "d" if conv in "dxXo" else "f" if conv in "feEgGaA" else "s" if conv in "sS" else conv.lower()
        args.append((int(m.group("pos")) if m.group("pos") else None, cls))
    if args and any(p is None for p, _ in args) and any(p is not None for p, _ in args):
        issues.add("mixes positional (%1$s) and non-positional (%s) arguments")
    return args, issues


def arg_signature(args):
    """{position: conversion} with positions filled in left to right for non-positional args."""
    sig, nxt = {}, 1
    for pos, cls in args:
        if pos is None:
            pos, nxt = nxt, nxt + 1
        sig.setdefault(pos, cls)
    return sig


def unescaped_apostrophe(raw):
    """aapt2 rejects ' unless escaped (\\') or the whole string is in double quotes."""
    i, quoted = 0, False
    while i < len(raw):
        ch = raw[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            quoted = not quoted
        elif ch == "'" and not quoted:
            return True
        i += 1
    return False


def tags(el):
    found = [c.tag.lower() for c in el.iter() if c is not el and "{" not in c.tag]
    found += [t.lower() for t in TAG.findall(plain_text(el))]
    return sorted(found)


def load(path):
    """Parses one values XML file into {"string": {}, "plurals": {}, "array": {}, "notranslate": set()}."""
    res = {"string": {}, "plurals": {}, "array": {}, "notranslate": set(), "where": {}}
    root = ET.parse(path).getroot()
    for el in root:
        name = el.get("name")
        if not name:
            continue
        no_tr = el.get("translatable") == "false"
        if el.tag == "string":
            res["string"][name] = el
        elif el.tag == "plurals":
            res["plurals"][name] = {item.get("quantity"): item for item in el.findall("item")}
        elif el.tag in ("string-array", "array"):
            res["array"][name] = el.findall("item")
        else:
            continue
        res["where"][name] = path
        if no_tr:
            res["notranslate"].add(name)
    return res


def load_folder(folder):
    merged = {"string": {}, "plurals": {}, "array": {}, "notranslate": set(), "where": {}, "errors": []}
    for path in sorted(glob.glob(os.path.join(folder, "*.xml"))):
        try:
            res = load(path)
        except ET.ParseError as e:
            merged["errors"].append((path, str(e)))
            continue
        if not (res["string"] or res["plurals"] or res["array"]):
            continue
        for kind in ("string", "plurals", "array", "where"):
            merged[kind].update(res[kind])
        merged["notranslate"] |= res["notranslate"]
    return merged


class Report:
    def __init__(self):
        self.issues = []

    def add(self, level, locale, check, name, message, file=None):
        self.issues.append({"level": level, "locale": locale, "check": check, "name": name,
                            "message": message, "file": file})


def check_text(rep, locale, name, base_el, el, file):
    """Checks that apply to one translated string against the base string."""
    base_raw, raw = raw_text(base_el), raw_text(el)
    if unescaped_apostrophe(raw):
        rep.add("error", locale, "apostrophe", name, "unescaped ' (aapt2 fails: write \\' )", file)
    if not raw.strip():
        rep.add("warning", locale, "empty", name, "empty translation", file)
    if tags(base_el) != tags(el):
        rep.add("warning", locale, "markup", name,
                "markup %s differs from the base %s" % (fmt_tags(tags(el)), fmt_tags(tags(base_el))), file)
    if base_el.get("formatted") == "false" or el.get("formatted") == "false":
        return
    b_args, _ = format_args(base_raw)
    t_args, problems = format_args(raw)
    for p in problems:
        rep.add("error", locale, "format", name, p, file)
    b_sig, t_sig = arg_signature(b_args), arg_signature(t_args)
    if b_sig != t_sig:
        rep.add("error", locale, "format", name,
                "format arguments %s do not match the base %s (crashes with IllegalFormatException or shows the "
                "wrong value)" % (fmt_sig(t_sig), fmt_sig(b_sig)), file)


def fmt_tags(found):
    return " ".join("<%s>" % t for t in found) if found else "(none)"


def fmt_sig(sig):
    return "[" + ", ".join("%%%d$%s" % (k, v) for k, v in sorted(sig.items())) + "]" if sig else "[none]"


def same_text(a, b):
    return a.strip() == b.strip() and re.search(r"[A-Za-z]{4,}", a) is not None


def check_locale(rep, locale, lang, base, tr, overlay=False):
    """overlay: a region folder (values-pt-rBR) on top of its language folder; missing keys fall back there."""
    where = tr["where"]
    for name, el in tr["string"].items():
        file = where.get(name)
        if name in base["notranslate"]:
            rep.add("warning", locale, "not-translatable", name,
                    'translatable="false" in the base, but translated here, so this locale shows the translation; '
                    'delete it, or drop translatable="false" if it should be translated', file)
            continue
        if name not in base["string"]:
            rep.add("error", locale, "extra", name, "only in this locale: devices in other languages throw "
                    "Resources.NotFoundException if the code uses it (or the key was renamed in the base)", file)
            continue
        check_text(rep, locale, name, base["string"][name], el, file)
        if same_text(plain_text(base["string"][name]), plain_text(el)):
            rep.add("info", locale, "untranslated", name, "same text as the base language", file)
    missing = [] if overlay else [n for n in base["string"] if n not in base["notranslate"] and n not in tr["string"]]
    for name in missing:
        rep.add("warning", locale, "missing", name, "no translation (the default text is shown)", None)
    # Plurals
    need = REQUIRED.get(lang)
    for name, items in tr["plurals"].items():
        if name not in base["plurals"]:
            rep.add("error", locale, "extra", name, "plurals only in this locale", where.get(name))
            continue
        if need is not None:
            lacking = sorted(need - set(items), key=["zero", "one", "two", "few", "many", "other"].index)
            if lacking:
                rep.add("error", locale, "plurals", name,
                        'missing quantity %s, which %s needs: those numbers fall back to "other" and read wrong' % (
                            ", ".join(lacking), lang), where.get(name))
            unused = set(items) - need - OPTIONAL.get(lang, set())
            if "zero" in unused:
                rep.add("warning", locale, "plurals", name, 'quantity "zero" is never used in %s: Android picks '
                        '"other" for 0. Use a separate string for "no items".' % lang, where.get(name))
            if unused - {"zero"}:
                rep.add("info", locale, "plurals", name, "quantity %s is never used in %s" % (
                    ", ".join(sorted(unused - {"zero"})), lang), where.get(name))
        base_other = base["plurals"][name].get("other")
        for q, item in items.items():
            if base_other is not None:
                b_sig = arg_signature(format_args(raw_text(base_other))[0])
                t_sig = arg_signature(format_args(raw_text(item))[0])
                # "one" may drop the number ("an item"), but must not add or change arguments.
                ok = t_sig == b_sig or (q in ("one", "zero", "two") and all(b_sig.get(k) == v for k, v in t_sig.items()))
                if ok and q == "one" and b_sig and not t_sig and lang in ONE_IS_NOT_ONLY_1:
                    rep.add("warning", locale, "plurals", "%s[one]" % name,
                            '"one" in %s is also used for numbers other than 1 (21, 31, ... or 0), but this text '
                            "drops the number argument" % lang, where.get(name))
                if not ok:
                    rep.add("error", locale, "format", "%s[%s]" % (name, q),
                            "format arguments %s do not match the base %s" % (fmt_sig(t_sig), fmt_sig(b_sig)), where.get(name))
            if unescaped_apostrophe(raw_text(item)):
                rep.add("error", locale, "apostrophe", "%s[%s]" % (name, q), "unescaped ' (aapt2 fails: write \\' )", where.get(name))
    for name in ([] if overlay else base["plurals"]):
        if name not in base["notranslate"] and name not in tr["plurals"]:
            rep.add("warning", locale, "missing", name, "no translation for plurals", None)
    # Arrays
    for name, items in tr["array"].items():
        if name in base["array"] and len(items) != len(base["array"][name]):
            rep.add("error", locale, "array", name, "%d items, the base has %d (index lookups go wrong)" % (
                len(items), len(base["array"][name])), where.get(name))
        for i, t in enumerate(items):
            if unescaped_apostrophe(raw_text(t)):
                rep.add("error", locale, "apostrophe", "%s[%d]" % (name, i), "unescaped ' (aapt2 fails: write \\' )", where.get(name))


def check_base(rep, base):
    for name, el in base["string"].items():
        raw, file = raw_text(el), base["where"].get(name)
        if unescaped_apostrophe(raw):
            rep.add("error", "base", "apostrophe", name, "unescaped ' (aapt2 fails: write \\' )", file)
        if el.get("formatted") == "false":
            continue
        args, problems = format_args(raw)
        for p in problems:
            rep.add("error", "base", "format", name, p, file)
        if len(args) > 1 and any(pos is None for pos, _ in args) and not problems:
            rep.add("warning", "base", "format", name,
                    "several non-positional arguments: use %1$s, %2$d so translators can reorder them", file)


def analyze(res_dir, base_folder="values", base_lang="en"):
    rep = Report()
    base_dir = os.path.join(res_dir, base_folder)
    if not os.path.isdir(base_dir):
        rep.add("error", "base", "setup", "-", "no %s/ folder in %s" % (base_folder, res_dir))
        return summarize(rep, [])
    base = load_folder(base_dir)
    for path, err in base["errors"]:
        rep.add("error", "base", "xml", os.path.basename(path), "XML parse error: %s" % err, path)
    check_base(rep, base)
    locales, overlays = [], set()
    for folder in sorted(glob.glob(os.path.join(res_dir, "values-*"))):
        name = os.path.basename(folder)
        lang = lang_of(name)
        if not lang:
            continue  # values-night, values-v21, values-sw600dp ...
        tr = load_folder(folder)
        for path, err in tr["errors"]:
            rep.add("error", name, "xml", os.path.basename(path), "XML parse error: %s" % err, path)
        if not (tr["string"] or tr["plurals"] or tr["array"]):
            continue
        locales.append(name)
        m = QUALIFIER.match(name)
        region = bool(m.group("region")) or (m.group("bcp") or "").count("+") >= 1
        overlay = region and (os.path.isdir(os.path.join(res_dir, "values-" + lang)) or lang == base_lang)
        if overlay:
            overlays.add(name)
        check_locale(rep, name, lang, base, tr, overlay)
    return summarize(rep, locales, base, overlays)


def summarize(rep, locales, base=None, overlays=()):
    counts = {lvl: sum(1 for i in rep.issues if i["level"] == lvl) for lvl in ("error", "warning", "info")}
    coverage = {}
    if base:
        total = len([n for n in base["string"] if n not in base["notranslate"]])
        for loc in locales:
            if loc in overlays:
                coverage[loc] = None  # a region overlay: what it lacks comes from its language folder
                continue
            missing = sum(1 for i in rep.issues if i["locale"] == loc and i["check"] == "missing"
                          and i["name"] in base["string"])
            coverage[loc] = round(100.0 * (total - missing) / total, 1) if total else 100.0
    return {"locales": locales, "counts": counts, "coverage": coverage, "issues": rep.issues}


ORDER = {"error": 0, "warning": 1, "info": 2}
COLLAPSE = ("missing", "untranslated")


def collapse(rows, keep=5):
    """More than `keep` missing or untranslated names in one locale become one row."""
    out, groups = [], {}
    for i in rows:
        if i["check"] in COLLAPSE:
            groups.setdefault((i["locale"], i["check"]), []).append(i)
        else:
            out.append(dict(i, name="`%s`" % i["name"]))
    for (loc, check), items in groups.items():
        if len(items) <= keep:
            out += [dict(i, name="`%s`" % i["name"]) for i in items]
        else:
            names = ", ".join("`%s`" % i["name"] for i in items[:keep])
            out.append({"locale": loc, "check": check, "name": "%d names" % len(items),
                        "message": "%s: %s, ..." % (items[0]["message"], names)})
    return sorted(out, key=lambda i: (i["locale"], i["check"]))


def to_markdown(r, show_info=False):
    c = r["counts"]
    out = ["# strings.xml QA", "",
           "%d locale%s checked: %d error%s, %d warning%s, %d note%s." % (
               len(r["locales"]), "" if len(r["locales"]) == 1 else "s",
               c["error"], "" if c["error"] == 1 else "s", c["warning"], "" if c["warning"] == 1 else "s",
               c["info"], "" if c["info"] == 1 else "s"), ""]
    if r["coverage"]:
        out += ["| Locale | Translated |", "|---|---|"]
        out += ["| %s | %s |" % (loc, "overlay (falls back to its language folder)" if pct is None else "%s%%" % pct)
                for loc, pct in r["coverage"].items()]
        out.append("")
    issues = sorted(r["issues"], key=lambda i: (ORDER[i["level"]], i["locale"], i["check"], i["name"]))
    for level, title in (("error", "Errors"), ("warning", "Warnings"), ("info", "Notes")):
        rows = [i for i in issues if i["level"] == level]
        if not rows or (level == "info" and not show_info):
            if rows:
                out += ["%d note%s hidden (untranslated look-alikes, unused plural quantities); --all shows them." % (
                    len(rows), "" if len(rows) == 1 else "s"), ""]
            continue
        out += ["## " + title, "", "| Locale | Check | Name | Problem |", "|---|---|---|---|"]
        for i in collapse(rows):
            out.append("| %s | %s | %s | %s |" % (i["locale"], i["check"], i["name"], i["message"].replace("|", "\\|")))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check Android strings.xml translations against the base language.")
    ap.add_argument("res_dir", help="a module's res/ folder, e.g. app/src/main/res")
    ap.add_argument("--base", default="values", help="folder with the default language (default: values)")
    ap.add_argument("--base-lang", default="en", help="language of the default folder (default: en)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--all", action="store_true", help="include notes (untranslated look-alikes and the like)")
    ap.add_argument("--strict", action="store_true", help="exit 1 on warnings as well as errors")
    args = ap.parse_args(argv)
    r = analyze(args.res_dir, args.base, args.base_lang)
    sys.stdout.write(json.dumps(r, indent=2, ensure_ascii=False) + "\n" if args.json else to_markdown(r, args.all))
    if r["counts"]["error"] or (args.strict and r["counts"]["warning"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
