#!/usr/bin/env python3
"""Explain and fix Gradle "Duplicate class" / "defined multiple times" build errors.

Reads the build output (AGP's checkDuplicateClasses task, or D8/R8's "Type ... is
defined multiple times"), groups the duplicates by the pair of modules that clash,
names known causes, and suggests the Gradle change. With the dependency tree
(`./gradlew :app:dependencies --configuration releaseRuntimeClasspath`) it also
shows which of your dependencies pulls each side in.

Usage:
    python3 gradle_conflicts.py BUILD_LOG [--deps DEPENDENCIES_TXT] [--json]

Standard library only. Reads the files it is given and writes to stdout.
"""
import argparse
import json
import re
import sys
from collections import OrderedDict

COORD = r"[\w.\-]+:[\w.\-]+:[\w.\-+]+"
DUPLICATE = re.compile(r"Duplicate class (?P<cls>[\w.$]+) found in (?:the following )?modules?\s*:?\s*(?P<rest>.+)")
COORD_IN_PARENS = re.compile(r"\((?P<coord>" + COORD + r")\)")
D8_MULTIPLE = re.compile(r"Type (?P<cls>[\w.$]+) is defined multiple times: (?P<rest>.+)")
CACHE_JAR = re.compile(r"files-2\.1/(?P<group>[^/]+)/(?P<artifact>[^/]+)/(?P<version>[^/]+)/")
TRANSFORMED = re.compile(r"/(?:jetified-)?(?P<name>[A-Za-z][\w.\-]*?)-(?P<version>\d[\w.\-]*?)(?:-runtime|-api)?(?:/jars)?/classes\.jar")
LOCAL_JAR = re.compile(r"/libs/(?P<name>[^/:,]+\.jar)")

# Known clashes: (label, test on the set of "group:artifact" keys, explanation, fix builder(modules)).
# A fix is (title, language, code).
def _has(keys, *wanted):
    return all(any(k == w or k.startswith(w) for k in keys) for w in wanted)


def _stdlib_version(modules):
    return next((version(m) for m in modules if key(m) == "org.jetbrains.kotlin:kotlin-stdlib"), "<your Kotlin version>")


def _newest(modules):
    return max(modules, key=lambda m: [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", version(m))])


def _same_androidx_group(keys):
    groups = {k.split(":")[0] for k in keys}
    return len(keys) > 1 and len(groups) == 1 and next(iter(groups)).startswith("androidx.")


KNOWN = [
    ("Kotlin stdlib jdk7/jdk8 split",
     lambda k: _has(k, "org.jetbrains.kotlin:kotlin-stdlib") and
     any(x in k for x in ("org.jetbrains.kotlin:kotlin-stdlib-jdk8", "org.jetbrains.kotlin:kotlin-stdlib-jdk7")),
     "Since Kotlin 1.8 the jdk7/jdk8 classes live in kotlin-stdlib itself. An older kotlin-stdlib-jdk7/jdk8, "
     "pulled in by a library built with Kotlin < 1.8, now duplicates them. The Kotlin BOM moves them to the "
     "same version, where they are empty.",
     lambda mods: [("Align every Kotlin artifact with the Kotlin BOM (build.gradle.kts)", "kotlin",
                    'dependencies {\n    implementation(platform("org.jetbrains.kotlin:kotlin-bom:%s"))\n}' % _stdlib_version(mods)),
                   ("Or, in Groovy (build.gradle)", "groovy",
                    "dependencies {\n    implementation platform('org.jetbrains.kotlin:kotlin-bom:%s')\n}" % _stdlib_version(mods))]),
    ("Guava and listenablefuture",
     lambda k: "com.google.guava:guava" in k and "com.google.guava:listenablefuture" in k,
     "com.google.guava:listenablefuture:1.0 ships ListenableFuture, which Guava also contains. AndroidX libraries "
     "depend on listenablefuture 1.0; Guava 27+ depends on an empty 9999.0 version of it so the two never clash. "
     "Older Guava, or Guava from a fat jar, does clash.",
     lambda mods: [("Use the empty listenablefuture that Guava publishes for this (build.gradle.kts)", "kotlin",
                    'dependencies {\n    implementation("com.google.guava:listenablefuture:9999.0-empty-to-avoid-conflict-with-guava")\n}'),
                   ("Better, if you can: upgrade Guava to a current -android version", "kotlin",
                    'dependencies {\n    implementation("com.google.guava:guava:33.3.1-android")\n}')]),
    ("AndroidX artifacts at different versions",
     _same_androidx_group,
     "Classes moved between artifacts of the same AndroidX library (for example DefaultLifecycleObserver moved "
     "from lifecycle-common-java8 into lifecycle-common in 2.6, and the -ktx artifacts were merged into their "
     "main artifacts). With the artifacts at different versions both copies are present. Declaring the older one "
     "at the newer version fixes it; from that version on it is empty.",
     lambda mods: [("Declare the older artifact at the newer version (build.gradle.kts)", "kotlin",
                    "dependencies {\n" + "".join('    implementation("%s:%s")\n' % (key(m), version(_newest(mods)))
                                                 for m in mods if m != _newest(mods)) + "}")]),
    ("Old Android Support Library next to AndroidX",
     lambda k: any(x.startswith("com.android.support:") for x in k) and any(x.startswith("androidx.") for x in k),
     "A dependency still uses the pre-2018 Android Support Library, which AndroidX replaced; both copies end up in the app.",
     lambda mods: [("Let Jetifier rewrite the old library (gradle.properties)", "properties",
                    "android.useAndroidX=true\nandroid.enableJetifier=true"),
                   ("Better: update or replace the library that still needs com.android.support "
                    "(the 'comes from' lines name it); Jetifier slows every build.", "", "")]),
    ("Bouncy Castle jdk15on next to jdk18on",
     lambda k: any("jdk15on" in x for x in k) and any("jdk18on" in x for x in k),
     "Bouncy Castle renamed its artifacts from *-jdk15on to *-jdk18on; both carry the same classes.",
     lambda mods: [("Drop the old jdk15on artifacts (build.gradle.kts)", "kotlin",
                    'configurations.configureEach {\n' +
                    "".join('    exclude(group = "org.bouncycastle", module = "%s")\n' % key(m).split(":")[1]
                            for m in mods if "jdk15on" in m) + '}')]),
    ("protobuf-java next to protobuf-javalite",
     lambda k: "com.google.protobuf:protobuf-java" in k and
     any(x in k for x in ("com.google.protobuf:protobuf-javalite", "com.google.protobuf:protobuf-lite")),
     "Full protobuf and protobuf-lite define the same runtime classes. Android apps should keep only javalite.",
     lambda mods: [("Keep javalite only (build.gradle.kts)", "kotlin",
                    'configurations.configureEach {\n    exclude(group = "com.google.protobuf", module = "protobuf-java")\n}')]),
    ("Two JetBrains annotations artifacts",
     lambda k: "org.jetbrains:annotations" in k and "com.intellij:annotations" in k,
     "com.intellij:annotations is the old name of org.jetbrains:annotations.",
     lambda mods: [("Exclude the old one (build.gradle.kts)", "kotlin",
                    'configurations.configureEach {\n    exclude(group = "com.intellij", module = "annotations")\n}')]),
    ("Hamcrest 1.x next to 2.x",
     lambda k: "org.hamcrest:hamcrest" in k and any(x in k for x in ("org.hamcrest:hamcrest-core", "org.hamcrest:hamcrest-library")),
     "Hamcrest 2 merged hamcrest-core and hamcrest-library into org.hamcrest:hamcrest.",
     lambda mods: [("Exclude the 1.x artifacts (build.gradle.kts)", "kotlin",
                    'configurations.configureEach {\n    exclude(group = "org.hamcrest", module = "hamcrest-core")\n'
                    '    exclude(group = "org.hamcrest", module = "hamcrest-library")\n}')]),
]


def key(coord):
    """group:artifact from group:artifact:version."""
    return ":".join(coord.split(":")[:2])


def version(coord):
    parts = coord.split(":")
    return parts[2] if len(parts) > 2 else ""


def from_path(path):
    """Best-effort module name for a jar path in a D8 message."""
    m = CACHE_JAR.search(path)
    if m:
        return "%s:%s:%s" % (m.group("group"), m.group("artifact"), m.group("version"))
    m = LOCAL_JAR.search(path)
    if m:
        return "libs/" + m.group("name")
    m = TRANSFORMED.search(path)
    if m:
        return "%s-%s" % (m.group("name"), m.group("version"))
    return path.strip().split(":")[0].rsplit("/", 1)[-1]


def parse_log(text):
    """Returns OrderedDict: tuple(sorted modules) -> list of class names."""
    groups = OrderedDict()
    for line in text.splitlines():
        m = DUPLICATE.search(line)
        if m:
            modules = [c.group("coord") for c in COORD_IN_PARENS.finditer(m.group("rest"))]
            if not modules:  # very old AGP: names only
                modules = [s.strip() for s in re.split(r"\band\b|,", m.group("rest")) if s.strip()]
            groups.setdefault(tuple(sorted(set(modules))), []).append(m.group("cls"))
            continue
        m = D8_MULTIPLE.search(line)
        if m:
            modules = [from_path(p) for p in m.group("rest").split(", ")]
            groups.setdefault(tuple(sorted(set(modules))), []).append(m.group("cls"))
    return groups


TREE_LINE = re.compile(r"^(?P<prefix>[|\\+\- ]*?)(?:\+---|\\---) (?P<node>.+?)\s*$")


def parse_tree(text):
    """Returns {"group:artifact": [path, ...]} where a path is a list of node labels from the root."""
    paths, stack = {}, []
    for line in text.splitlines():
        m = TREE_LINE.match(line)
        if not m:
            continue
        depth = len(m.group("prefix")) // 5
        node = m.group("node")
        label = re.sub(r"\s*\((?:\*|c|n)\)$", "", node)
        stack = stack[:depth] + [label]
        name = label.split(" -> ")[0]
        if name.startswith("project "):
            continue
        k = key(name)
        if k.count(":") == 1:
            paths.setdefault(k, []).append(list(stack))
    return paths


def resolved(label):
    """'g:a:1.0 -> 1.2' -> 'g:a:1.2'."""
    if " -> " in label:
        left, right = label.split(" -> ", 1)
        return "%s:%s" % (key(left), right.split()[0]) if right[0].isdigit() else right.split()[0]
    return label


def pulled_in_by(tree, coord):
    k = key(coord) if coord.count(":") >= 2 else None
    if not tree or not k or k not in tree:
        return []
    out = []
    for path in tree[k]:
        chain = " → ".join(resolved(p) for p in path)
        if chain not in out:
            out.append(chain)
    return out[:5]


def exclude_fixes(coord, chains):
    """Generic fix: exclude the module from the top-level dependency that brings it."""
    g, a = coord.split(":")[:2]
    tops = []
    for chain in chains:
        top = chain.split(" → ")[0]
        if top != chain and top not in tops:
            tops.append(top)
    fixes = [("Exclude %s:%s from %s (build.gradle.kts)" % (g, a, top), "kotlin",
              'implementation("%s") {\n    exclude(group = "%s", module = "%s")\n}' % (top, g, a)) for top in tops[:2]]
    fixes.append(("%sxclude %s:%s everywhere (build.gradle.kts)" % ("Or e" if fixes else "E", g, a), "kotlin",
                  'configurations.configureEach {\n    exclude(group = "%s", module = "%s")\n}' % (g, a)))
    return fixes


def as_fix(t):
    return {"title": t[0], "lang": t[1], "code": t[2]}


def diagnose(modules, classes, tree):
    keys = {key(m) for m in modules if m.count(":") >= 2}
    entry = {"modules": list(modules), "class_count": len(classes), "sample_classes": classes[:5],
             "cause": None, "explanation": None, "pulled_in_by": {}, "fixes": []}
    for m in modules:
        entry["pulled_in_by"][m] = pulled_in_by(tree, m)
    for label, test, why, fix in KNOWN:
        if keys and test(keys):
            entry["cause"], entry["explanation"] = label, why
            entry["fixes"] = [as_fix(f) for f in fix([m for m in modules if m.count(":") >= 2])]
            return entry
    jars = [m for m in modules if m.startswith("libs/")]
    if jars:
        entry["cause"] = "A local jar duplicates a dependency"
        entry["explanation"] = ("A .jar in libs/ contains classes another dependency also brings. Remove the jar and "
                                "keep the Maven artifact, or exclude the artifact if the jar must stay.")
        name = jars[0][len("libs/"):]
        entry["fixes"].append(as_fix((
            "Remove %s from the build (build.gradle.kts)" % name, "kotlin",
            'dependencies {\n    // delete implementation(files("libs/%s")), or, with a fileTree:\n'
            '    implementation(fileTree("libs") { include("*.jar"); exclude("%s") })\n}' % (name, name))))
    elif len({key(m) for m in modules}) == 1 and len(modules) > 1:
        entry["cause"] = "Two versions of one library"
        entry["explanation"] = ("The same library arrives in two versions, usually from a fat jar or a relocated copy. "
                                "Exclude the older one or force one version.")
    else:
        entry["cause"] = "Two libraries ship the same classes"
        entry["explanation"] = ("Usually one of them bundles (shades) a copy of the other, or one is an old name of the "
                                "other. Keep the newer or more complete one and exclude the other from whatever pulls it "
                                "in; if a vendor SDK bundles a common library, ask the vendor for a build without it.")
    # Never suggest excluding a direct dependency (that removes the library): prefer a transitive one.
    candidates = [m for m in modules if m.count(":") >= 2]
    if candidates:
        def direct(m):
            return any(" → " not in ch for ch in entry["pulled_in_by"].get(m, []))
        victim = sorted(candidates, key=direct)[0]
        extra = exclude_fixes(victim, entry["pulled_in_by"].get(victim, []))
        if entry["fixes"]:
            extra = [("Or keep the jar and e" + t[1:] if t.startswith("E") else t, lang, code)
                     for t, lang, code in extra[-1:]]
        entry["fixes"] += [as_fix(f) for f in extra]
    return entry


def merge_known(conflicts):
    """One entry per known cause: the jdk7 and jdk8 halves of the Kotlin split are one fix, not two."""
    out, seen = [], {}
    for c in conflicts:
        known = any(c["cause"] == k[0] for k in KNOWN)
        if known and c["cause"] in seen:
            m = seen[c["cause"]]
            for mod in c["modules"]:
                if mod not in m["modules"]:
                    m["modules"].append(mod)
                    m["pulled_in_by"][mod] = c["pulled_in_by"].get(mod, [])
            m["class_count"] += c["class_count"]
            m["sample_classes"] = (m["sample_classes"] + c["sample_classes"])[:5]
            continue
        if known:
            seen[c["cause"]] = c
        out.append(c)
    return out


def analyze(log_text, deps_text=None):
    groups = parse_log(log_text)
    tree = parse_tree(deps_text) if deps_text else {}
    conflicts = merge_known([diagnose(mods, classes, tree) for mods, classes in groups.items()])
    report = {"conflicts": conflicts, "duplicate_classes": sum(len(c) for c in groups.values()), "warnings": []}
    if not groups:
        report["warnings"].append('No "Duplicate class" or "is defined multiple times" lines found in the build output.')
    if groups and not deps_text:
        report["warnings"].append("Add the dependency tree (--deps) to see which of your dependencies pulls each module in.")
    return report


def to_markdown(r):
    out = ["# Duplicate classes", ""]
    if r["conflicts"]:
        n = len(r["conflicts"])
        out += ["%d duplicate class%s, %d cause%s." % (r["duplicate_classes"], "" if r["duplicate_classes"] == 1 else "es",
                                                       n, "" if n == 1 else "s"), ""]
    for i, c in enumerate(r["conflicts"], 1):
        out += ["## %d. %s" % (i, c["cause"]), ""]
        out.append("**Modules:** " + ", ".join("`%s`" % m for m in c["modules"]) + "  ")
        out.append("**Classes:** %d, e.g. %s" % (c["class_count"], ", ".join("`%s`" % s for s in c["sample_classes"][:3])))
        out += ["", c["explanation"], ""]
        for m, chains in c["pulled_in_by"].items():
            if chains:
                out.append("`%s` comes from:" % m)
                out += ["- %s" % (ch if " → " in ch else "your build file (direct dependency)") for ch in chains]
                out.append("")
        for f in c["fixes"]:
            out += ["**%s**" % f["title"], ""]
            if f["code"]:
                out += ["```" + f["lang"], f["code"], "```", ""]
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description='Explain and fix Gradle "Duplicate class" build errors.')
    ap.add_argument("log", help="the failing build output (copy from the Build window or ./gradlew assembleDebug)")
    ap.add_argument("--deps", help="output of ./gradlew :app:dependencies --configuration <variant>RuntimeClasspath")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    with open(args.log, encoding="utf-8", errors="replace") as f:
        log_text = f.read()
    deps_text = None
    if args.deps:
        with open(args.deps, encoding="utf-8", errors="replace") as f:
            deps_text = f.read()
    report = analyze(log_text, deps_text)
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else to_markdown(report))
    return 1 if report["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
