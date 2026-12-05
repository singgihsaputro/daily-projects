#!/usr/bin/env python3
"""Fix Android release builds broken by R8: missing classes and crashes after minify.

Reads any mix of: the Gradle build output, R8's missing_rules.txt, a crash stack
trace from a minified build, proguard-rules.pro and gradle.properties. Sorts the
missing classes into the ones that are safe to ignore (compile-time annotations,
optional integrations, desktop-Java code paths) and the ones that point to a
real missing dependency, writes the rules to add, and recognises the usual
runtime crashes of R8 full mode (Gson, Retrofit, reflection). Standard library
only; it only reads the files.
"""
import argparse
import json
import os
import re
import sys

QNAME = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+"
MISSING = re.compile(r"Missing class:? (" + QNAME + r")(?: \(referenced from: (.*?)\))?\s*$", re.M)
PG_WARN = re.compile(r"Warning: (" + QNAME + r"): can't find referenced class (" + QNAME + r")")
DONTWARN = re.compile(r"^\s*-dontwarn\s+(\S+)", re.M)
MULTI = re.compile(r"Type (" + QNAME + r") is defined multiple times")
FRAME = re.compile(r"^\s*at (" + QNAME + r")\.([\w$<>]+)\((.*?)\)", re.M)

ANNOTATIONS = [
    ("javax.annotation.", "javax / JSR-305 annotations"),
    ("com.google.errorprone.annotations.", "Error Prone annotations"),
    ("org.checkerframework.", "Checker Framework annotations"),
    ("org.codehaus.mojo.animal_sniffer.", "Animal Sniffer annotations"),
    ("com.google.j2objc.annotations.", "J2ObjC annotations"),
    ("edu.umd.cs.findbugs.annotations.", "SpotBugs annotations"),
    ("org.jetbrains.annotations.", "JetBrains annotations"),
    ("com.google.auto.value.", "AutoValue annotations"),
    ("com.google.auto.service.", "AutoService annotations"),
    ("org.joda.convert.", "Joda-Convert annotations"),
    ("lombok.", "Lombok"),
    ("org.osgi.annotation.", "OSGi annotations"),
]
OPTIONAL = [
    ("org.conscrypt.", "Conscrypt, an optional TLS provider OkHttp looks for"),
    ("org.bouncycastle.jsse.", "BouncyCastle JSSE, an optional TLS provider OkHttp looks for"),
    ("org.openjsse.", "OpenJSSE, an optional TLS provider OkHttp looks for"),
    ("com.android.org.conscrypt.", "Android's internal Conscrypt, looked up by reflection"),
    ("org.slf4j.impl.", "the SLF4J 1.x binding lookup (without a binding SLF4J just logs nothing)"),
    ("com.google.android.play.core.", "Play Core deferred components (used by Flutter)"),
    ("reactor.blockhound.", "BlockHound integration in kotlinx-coroutines-debug"),
    ("org.apache.log4j.", "Log4j 1, an optional logging backend"),
    ("org.apache.logging.log4j.", "Log4j 2, an optional logging backend"),
    ("org.apache.commons.logging.", "Commons Logging, an optional logging backend"),
    ("com.squareup.okhttp.", "OkHttp 2, an optional transport in older libraries"),
    ("com.oracle.svm.", "GraalVM native-image hooks"),
    ("org.graalvm.", "GraalVM hooks"),
    ("org.robolectric.", "Robolectric test hooks"),
]
JVM_ONLY = ["java.awt.", "javax.swing.", "java.beans.", "javax.naming.", "java.lang.management.", "javax.management.",
            "javax.script.", "javax.xml.stream.", "javax.xml.bind.", "javax.lang.model.", "javax.tools.", "java.rmi.",
            "javax.imageio.", "javax.servlet.", "jakarta.servlet.", "sun.", "com.sun.", "jdk.", "org.ietf.jgss.",
            "javax.security.auth.kerberos.", "org.w3c.dom.bootstrap.", "javax.activation.", "java.lang.ProcessHandle",
            "java.lang.StackWalker", "javax.sql.rowset."]
LIBS = [("io.flutter.", "Flutter engine"), ("okhttp3.", "OkHttp"), ("okio.", "Okio"), ("retrofit2.", "Retrofit"),
        ("com.google.gson.", "Gson"), ("com.fasterxml.jackson.", "Jackson"), ("com.squareup.picasso.", "Picasso"),
        ("com.squareup.moshi.", "Moshi"), ("io.grpc.", "gRPC"), ("com.google.crypto.tink.", "Tink (security-crypto)"),
        ("com.google.common.", "Guava"), ("kotlinx.coroutines.", "kotlinx.coroutines"), ("io.reactivex.", "RxJava"),
        ("com.bumptech.glide.", "Glide"), ("com.google.firebase.", "Firebase"), ("com.google.android.gms.", "Play services"),
        ("com.facebook.react.", "React Native"), ("com.facebook.", "Facebook SDK"), ("org.apache.http.", "Apache HttpClient"),
        ("org.apache.commons.", "Apache Commons"), ("org.apache.poi.", "Apache POI"), ("com.amazonaws.", "AWS SDK"),
        ("io.sentry.", "Sentry"), ("net.sqlcipher.", "SQLCipher"), ("ch.qos.logback.", "logback-android"),
        ("org.slf4j.", "SLF4J"), ("com.google.zxing.", "ZXing"), ("com.itextpdf.", "iText"), ("io.ktor.", "Ktor"),
        ("com.google.protobuf.", "Protobuf"), ("org.bouncycastle.", "BouncyCastle"), ("org.joda.time.", "Joda-Time"),
        ("com.tom_roush.pdfbox.", "PdfBox-Android"), ("org.koin.", "Koin"), ("dagger.", "Dagger/Hilt")]

RETROFIT_RULES = [
    "-keepattributes Signature, InnerClasses, EnclosingMethod",
    "-keepattributes RuntimeVisibleAnnotations, RuntimeVisibleParameterAnnotations",
    "-keep,allowobfuscation,allowshrinking interface retrofit2.Call",
    "-keep,allowobfuscation,allowshrinking class retrofit2.Response",
    "-keep,allowobfuscation,allowshrinking class kotlin.coroutines.Continuation",
]
GSON_RULES = [
    "-keepattributes Signature",
    "-keep,allowobfuscation,allowshrinking class com.google.gson.reflect.TypeToken",
    "-keep,allowobfuscation,allowshrinking class * extends com.google.gson.reflect.TypeToken",
]


def starts(name, prefixes):
    return any(name == p.rstrip(".") or name.startswith(p) for p in prefixes)


def library_of(context):
    """Name the library a 'referenced from' context belongs to."""
    if not context:
        return "", ""
    m = re.search(r"(" + QNAME + r")\.(?:<init>|<clinit>|[\w$]+)\(", context)
    if m:
        owner = m.group(1)
    else:                                # a field ("Type owner.field") or a class
        names = re.findall(QNAME, context)
        owner = names[-1] if names else ""
        if owner and owner.rsplit(".", 1)[-1][:1].islower():
            owner = owner.rsplit(".", 1)[0]
    for prefix, lib in LIBS:
        if owner.startswith(prefix):
            return owner, lib
    return owner, ""


def classify(cls, app_package):
    for prefix, what in ANNOTATIONS:
        if cls.startswith(prefix):
            return "annotation", what
    for prefix, what in OPTIONAL:
        if cls.startswith(prefix):
            return "optional", what
    if cls == "java.lang.invoke.StringConcatFactory":
        return "desugar", "Java 9+ string concatenation compiled into a library"
    if starts(cls, JVM_ONLY):
        return "jvm", "desktop/server Java API that Android doesn't have"
    if cls.startswith("android.support."):
        return "support", "old Android Support Library class"
    if app_package and cls.startswith(app_package + "."):
        return "own", "a class from your own app"
    if cls.startswith("org.slf4j."):
        return "dependency", "SLF4J API (org.slf4j:slf4j-api)"
    if cls.startswith(("com.google.firebase.", "com.google.android.gms.")):
        return "dependency", "a Firebase / Play services class"
    return "dependency", ""


def group_rule(classes, prefixes=()):
    """-dontwarn lines: a known prefix.** when it covers two or more classes, else pkg.** for three or more
    classes in one package, else one line per class."""
    rules, rest = [], []
    by_prefix = {}
    for c in sorted(classes):
        p = next((p for p in prefixes if c.startswith(p)), None)
        if p:
            by_prefix.setdefault(p, []).append(c)
        else:
            rest.append(c)
    for p, cs in sorted(by_prefix.items()):
        if len(cs) >= 2:
            rules.append("-dontwarn %s**" % p)
        else:
            rest.extend(cs)
    by_pkg = {}
    for c in sorted(rest):
        by_pkg.setdefault(c.rsplit(".", 1)[0], []).append(c)
    for pkg, cs in sorted(by_pkg.items()):
        rules.extend(["-dontwarn %s.**" % pkg] if len(cs) >= 3 else ["-dontwarn %s" % c for c in cs])
    return sorted(rules)


# ---------------------------------------------------------------- parsing

def parse(texts, app_package=""):
    st = {"missing": {}, "rules_files": [], "properties": {}, "trace": "", "build_log": False, "dupes": set(),
          "obfuscated_frames": 0, "frames": 0, "app_package": app_package}
    for name, text in texts:
        kind_hits = 0
        for m in MISSING.finditer(text):
            entry = st["missing"].setdefault(m.group(1), {"contexts": [], "more": 0})
            ctx = (m.group(2) or "").strip()
            if ctx:
                more = re.search(r" and (\d+) other contexts?$", ctx)
                if more:
                    entry["more"] = max(entry["more"], int(more.group(1)))
                    ctx = ctx[:more.start()]
                if ctx not in entry["contexts"]:
                    entry["contexts"].append(ctx)
            kind_hits += 1
        for m in PG_WARN.finditer(text):
            entry = st["missing"].setdefault(m.group(2), {"contexts": [], "more": 0})
            if m.group(1) not in entry["contexts"]:
                entry["contexts"].append(m.group(1))
            kind_hits += 1
        for m in MULTI.finditer(text):
            st["dupes"].add(m.group(1))
        if "minify" in text and ("R8" in text or "Missing class" in text) or "missing_rules.txt" in text:
            st["build_log"] = True
        rules_like = re.findall(r"^\s*-(?:keep\w*|dontwarn|dontobfuscate|dontshrink|dontoptimize|ignorewarnings|"
                                r"keepattributes|assumenosideeffects|if|repackageclasses|allowaccessmodification)\b",
                                text, re.M)
        missing_rules = "generated automatically by the Android Gradle plugin" in text
        if rules_like and not missing_rules:
            st["rules_files"].append((name, text))
        elif missing_rules:
            for m in DONTWARN.finditer(text):
                st["missing"].setdefault(m.group(1), {"contexts": [], "more": 0})
        if re.search(r"^\s*android\.[\w.]+\s*=", text, re.M):
            for m in re.finditer(r"^\s*([\w.]+)\s*=\s*(\S+)", text, re.M):
                st["properties"][m.group(1)] = m.group(2)
        frames = FRAME.findall(text)
        if frames:
            st["trace"] += "\n" + text
            st["frames"] += len(frames)
            st["obfuscated_frames"] += sum(1 for cls, meth, src in frames if is_obfuscated(cls, meth, src))
        elif re.search(r"(Exception|Error):", text) and not kind_hits and not rules_like:
            st["trace"] += "\n" + text
    return st


def is_obfuscated(cls, meth, src):
    parts = cls.split(".")
    short_parts = sum(1 for p in parts if len(p) <= 2)
    return (src in ("Unknown Source", "SourceFile") or src.startswith(("SourceFile:", "Unknown Source:"))) and \
        (short_parts >= max(1, len(parts) - 1) or (len(meth) <= 2 and len(parts[-1]) <= 2))


# ---------------------------------------------------------------- analysis

def analyze(texts, app_package=""):
    st = parse(texts, app_package)
    res = {"missing": [], "rules": [], "findings": [], "verdict": "", "summary": {}}
    find = res["findings"]

    def add(severity, kind, title, evidence, fix, rules=None):
        find.append({"severity": severity, "kind": kind, "title": title, "evidence": evidence, "fix": fix,
                     "rules": rules or []})

    recognised = st["missing"] or st["rules_files"] or st["trace"].strip() or st["dupes"] or st["properties"]
    if not recognised:
        res["verdict"] = "nothing recognised"
        return res

    # ---- missing classes
    cats = {}
    for cls, info in sorted(st["missing"].items()):
        if "*" in cls:
            continue
        cat, what = classify(cls, app_package)
        owner, lib = ("", "")
        for ctx in info["contexts"]:
            owner, lib = library_of(ctx)
            if owner:
                break
        row = {"class": cls, "category": cat, "what": what, "referenced_from": owner, "library": lib,
               "contexts": info["contexts"][:3], "more_contexts": info["more"]}
        res["missing"].append(row)
        cats.setdefault(cat, []).append(row)
    res["summary"] = {k: len(v) for k, v in cats.items()}

    existing = set()
    for _, text in st["rules_files"]:
        existing.update(m.group(1) for m in DONTWARN.finditer(text))

    def covered(cls):
        for r in existing:
            if r == cls or (r.endswith(".**") and cls.startswith(r[:-2])) or (r.endswith(".*") and cls.rsplit(".", 1)[0] == r[:-2]):
                return True
        return False

    def libs_txt(rows):
        libs = sorted({r["library"] for r in rows if r["library"]})
        return " (referenced by %s)" % ", ".join(libs) if libs else ""

    safe_rows = cats.get("annotation", []) + cats.get("optional", []) + cats.get("desugar", [])
    if safe_rows:
        rules = group_rule([r["class"] for r in safe_rows], [p for p, _ in ANNOTATIONS + OPTIONAL])
        whats = sorted({r["what"] for r in safe_rows})
        safe_libs = sorted({r["library"] for r in safe_rows if r["library"]})
        add("problem", "missing_safe", "%s safe to ignore with -dontwarn" % plural(len(safe_rows), "missing class", "missing classes"),
            "%s.%s" % ("; ".join(whats), " Referenced by %s." % ", ".join(safe_libs) if safe_libs else ""),
            "These are only referenced by code paths your app doesn't run (annotations are compile-time only; optional "
            "integrations are looked up at runtime). Add the rules below to proguard-rules.pro." +
            (" For Play Core: if you use Flutter deferred components, add the "
             "com.google.android.play:feature-delivery dependency instead." if any(r["class"].startswith("com.google.android.play.core.") for r in safe_rows) else "") +
            (" For StringConcatFactory: updating the Android Gradle Plugin usually fixes it without a rule." if cats.get("desugar") else ""),
            rules)
    if cats.get("jvm"):
        rows = cats["jvm"]
        add("warning", "missing_jvm", "%s from desktop/server Java that Android doesn't have" % plural(len(rows), "missing class", "missing classes"),
            "%s%s." % (", ".join(r["class"] for r in rows[:6]) + ("\u2026" if len(rows) > 6 else ""), libs_txt(rows)),
            "The library has code paths for the JVM that reference these. -dontwarn is fine if your app never reaches "
            "them (the usual case for Jackson, Log4j and Apache libraries); if it does, it crashes at runtime with "
            "NoClassDefFoundError and that feature of the library isn't usable on Android.",
            group_rule([r["class"] for r in rows]))
    if cats.get("support"):
        rows = cats["support"]
        add("problem", "missing_support", "%s from the old Android Support Library" % plural(len(rows), "missing class", "missing classes"),
            "%s%s." % (", ".join(r["class"] for r in rows[:6]), libs_txt(rows)),
            "A dependency was built against android.support.* and your app uses AndroidX. Update that library to an "
            "AndroidX version; if there is none, set android.enableJetifier=true in gradle.properties. Don't -dontwarn "
            "these: the code that uses them crashes at runtime.")
    if cats.get("own"):
        rows = cats["own"]
        add("problem", "missing_own", "%s from your own package %s missing" % (plural(len(rows), "class", "classes"),
                                                                                 "is" if len(rows) == 1 else "are"),
            ", ".join(r["class"] for r in rows[:6]) + ".",
            "Usually a class that exists only in the debug source set or another build variant, a module that isn't a "
            "dependency of the release build, or generated code (Room, Hilt, data binding) whose processor didn't run "
            "for release. Fix the build setup; never -dontwarn your own classes.")
    if cats.get("dependency"):
        rows = cats["dependency"]
        hints = sorted({r["what"] for r in rows if r["what"]})
        add("problem", "missing_dependency", "%s that point to a missing dependency" % plural(len(rows), "missing class", "missing classes"),
            "%s%s.%s" % (", ".join(r["class"] for r in rows[:6]) + ("\u2026" if len(rows) > 6 else ""), libs_txt(rows),
                         " " + "; ".join(hints) + "." if hints else ""),
            "Find which artifact provides them (./gradlew :app:dependencies --configuration releaseRuntimeClasspath, "
            "or search the class name on Maven Central). Common causes: a compileOnly dependency the library needs at "
            "runtime, two libraries needing different major versions, or an optional feature of the library. Add the "
            "dependency if the feature is used; only if it isn't, -dontwarn exactly these classes.")
    already = [r["class"] for r in res["missing"] if covered(r["class"])]
    if already:
        add("warning", "rules_not_applied", "%s already %s a -dontwarn rule but R8 still reports %s"
            % (plural(len(already), "class", "classes"), "has" if len(already) == 1 else "have",
               "it" if len(already) == 1 else "them"),
            ", ".join(already[:6]) + ".",
            "The rules file you passed isn't the one the build uses. Check proguardFiles(...) in the release build type "
            "of app/build.gradle(.kts), and that the rule is in the app module (a library module's rules need "
            "consumerProguardFiles).")

    if st["dupes"]:
        add("warning", "duplicate_class", "%s defined more than once" % plural(len(st["dupes"]), "class", "classes"),
            ", ".join(sorted(st["dupes"])[:5]) + ".",
            "This is a duplicate dependency, not a missing class: two artifacts ship the same class. Exclude one of them "
            "in Gradle; keep rules don't fix it.")

    # ---- runtime crashes after minify
    trace = st["trace"]
    if trace:
        runtime_findings(trace, add, app_package)
    if st["frames"] and st["obfuscated_frames"] >= max(2, st["frames"] // 3):
        add("info", "obfuscated", "The stack trace is obfuscated",
            "%d of %d frames have shortened names (a.b.c(SourceFile))." % (st["obfuscated_frames"], st["frames"]),
            "Deobfuscate it first with the mapping of that exact build: retrace app/build/outputs/mapping/release/mapping.txt "
            "crash.txt (retrace is in the Android SDK cmdline-tools). Play Console deobfuscates its reports when the "
            "mapping is there (an .aab carries it; for an APK, upload mapping.txt). Keep -keepattributes "
            "SourceFile,LineNumberTable for line numbers.")

    # ---- rules files
    for name, text in st["rules_files"]:
        audit_rules(name, text, add)

    props = st["properties"]
    if props.get("android.enableR8.fullMode", "").lower() == "false":
        add("info", "full_mode_off", "R8 full mode is switched off",
            "gradle.properties: android.enableR8.fullMode=false (full mode is the default since AGP 8.0).",
            "Fine as a stopgap. Full mode also strips generic signatures and constructors nothing calls; before "
            "turning it back on, test the release build's JSON parsing (Gson, Retrofit) and anything loaded by name.")

    order = {"problem": 0, "warning": 1, "info": 2}
    find.sort(key=lambda f: order[f["severity"]])
    seen = []
    for f in find:
        for r in f["rules"]:
            if r not in seen:
                seen.append(r)
    res["rules"] = seen
    if st["missing"]:
        n = len(res["missing"])
        safe = len(safe_rows)
        res["verdict"] = ("R8 stopped on %s, %s" % (plural(n, "missing class", "missing classes"),
                          "all safe to ignore" if safe == n else "%d safe to ignore, %d %s a closer look"
                          % (safe, n - safe, "needs" if n - safe == 1 else "need")))
    elif find:
        res["verdict"] = find[0]["title"]
    else:
        res["verdict"] = "No R8 problem found"
    return res


def runtime_findings(trace, add, app_package):
    retrofit = "retrofit2." in trace
    if re.search(r"Class cannot be cast to (?:class )?java\.lang\.reflect\.ParameterizedType", trace) or \
            re.search(r"Missing type parameter|TypeToken must be created with a type argument", trace):
        rules = (GSON_RULES[1:] + RETROFIT_RULES) if retrofit else list(GSON_RULES)
        add("problem", "generic_signature", "Generic type information was stripped (%s)" % ("Retrofit and Gson" if retrofit else "Gson TypeToken"),
            first_line(trace, r"ParameterizedType|Missing type parameter|TypeToken must be created"),
            "R8 full mode removes generic signatures that nothing seems to need. Keep them for TypeToken%s. Recent Gson "
            "and Retrofit versions ship these rules; on older ones add them yourself." % (" and Retrofit's Call/Response" if retrofit else ""),
            rules)
    if re.search(r"Unable to create call adapter|Response must include generic type|"
                 r"return type must be parameterized as Call", trace):
        add("problem", "retrofit_full_mode", "Retrofit lost the return types of the API interface",
            first_line(trace, r"Unable to create call adapter|Response must include generic type|must be parameterized"),
            "Add Retrofit's R8 full-mode rules (below) or update Retrofit; suspend functions also need "
            "kotlin.coroutines.Continuation kept.", RETROFIT_RULES)
    m = re.search(r"Unable to invoke no-args constructor for (?:class )?(" + QNAME + r")|"
                  r"Abstract classes can't be instantiated!.*?(?:Class name|class): (" + QNAME + r")", trace, re.S)
    if m:
        cls = m.group(1) or m.group(2)
        pkg = model_package(cls)
        add("problem", "gson_model", "Gson can't create %s after minify" % cls,
            first_line(trace, r"no-args constructor|Abstract classes can't be instantiated"),
            "R8 removed its constructor or made the class abstract because nothing in the code creates it. Keep the "
            "model classes Gson builds by reflection (and use @SerializedName on their fields so renaming can't break "
            "the JSON names).",
            ["-keep class %s.** { <init>(...); <fields>; }" % pkg])
    for m in re.finditer(r"Unable to create converter for (?:class )?(" + QNAME + r")", trace):
        pkg = model_package(m.group(1))
        add("problem", "converter", "No JSON converter for %s after minify" % m.group(1),
            first_line(trace, r"Unable to create converter"),
            "Usually the model class or its fields were renamed or removed. Keep the model package and make sure every "
            "field has @SerializedName (Gson) or @Json (Moshi), or use code generation (Moshi codegen, "
            "kotlinx.serialization).",
            ["-keep class %s.** { <init>(...); <fields>; }" % pkg])
        break
    m = re.search(r"Serializer for class '([\w$.]+)' is not found", trace)
    if m:
        add("problem", "kotlinx_serialization", "kotlinx.serialization lost the serializer for %s" % m.group(1),
            first_line(trace, r"Serializer for class"),
            "Update kotlinx-serialization (its R8 rules come with the library) and use the generated serializer "
            "(Json.decodeFromString<T>() with @Serializable on the class) instead of serializer lookup by reflection. "
            "Classes with a named companion object need that companion kept.")
    m = re.search(r"java\.lang\.(ClassNotFoundException|NoSuchMethodException|NoSuchFieldException):\s*(\S+)", trace)
    if m:
        exc, target = m.group(1), m.group(2).rstrip(".,;")
        line = first_line(trace, re.escape(exc))
        if exc == "ClassNotFoundException":
            cls, rule = target, "-keep class %s { <init>(...); }" % target
            what = "is loaded by name but R8 removed or renamed it"
        elif exc == "NoSuchMethodException" and "." in target:
            cls, member = target.rsplit(".", 1)
            rule = ("-keep class %s { <init>(...); }" % cls if member == "<init>"
                    else "-keepclassmembers class %s { *** %s(...); }" % (cls, member))
            what = "has a method (%s) looked up by reflection" % member
        else:
            cls, rule = "", "-keepclassmembers class <the class that declares it> { *** %s; }" % target
            what = ""
        if cls and len(cls.split(".")[-1]) <= 2 and all(len(p) <= 2 for p in cls.split(".")[:-1]):
            add("warning", "reflection_obfuscated", "%s for an obfuscated name (%s)" % (exc, target), line,
                "Something stored or built a class name at runtime from an obfuscated class (for example "
                "getClass().getName() saved in preferences or a database). Retrace the name, then keep that class.")
        elif cls:
            add("problem", "reflection", "%s %s" % (cls, what), line,
                "Nothing references it directly in code (it's named in Class.forName, XML, JSON or a library "
                "config), so R8 treats it as unused. Keep it, or annotate it with @androidx.annotation.Keep.", [rule])
        else:
            add("problem", "reflection", "NoSuchFieldException: field %s is looked up by reflection" % target, line,
                "R8 renamed or removed the field. Find the class that declares it in the stack trace and keep the "
                "field there (or annotate it with @androidx.annotation.Keep).", [rule])


def model_package(cls):
    parts = cls.split(".")
    return ".".join(parts[:-1]) if len(parts) > 1 else cls


def first_line(text, pattern):
    """The innermost (last) line matching, usually the 'Caused by:' root cause."""
    hits = [ln.strip() for ln in text.splitlines() if re.search(pattern, ln)]
    return short(hits[-1], 240) if hits else ""


def short(text, n):
    return text if len(text) <= n else text[:n - 1] + "\u2026"


def audit_rules(name, text, add):
    lines = [ln.strip() for ln in text.splitlines()]
    code = [ln for ln in lines if ln and not ln.startswith("#")]
    for ln in code:
        if re.match(r"^-dontwarn\s+(\*\*?|\*\*\.\*\*)\s*$", ln):
            add("problem", "dontwarn_all", "%s silences every missing class" % ln,
                "In %s." % name,
                "A real missing dependency then compiles fine and crashes at runtime. Replace it with -dontwarn rules "
                "for the specific classes R8 listed in missing_rules.txt.")
        elif ln == "-ignorewarnings":
            add("problem", "ignorewarnings", "-ignorewarnings hides R8's errors",
                "In %s." % name, "Remove it and add specific -dontwarn rules for the classes that are safe to ignore.")
        elif re.match(r"^-keep\s+class\s+(\*\*?|\*\*\.\*\*)\s*\{\s*\*;\s*\}", ln):
            add("warning", "keep_everything", "%s keeps every class: shrinking and obfuscation do almost nothing" % ln,
                "In %s." % name,
                "The release APK stays as big as debug. Remove it and keep only what is used by reflection.")
        elif ln in ("-dontshrink", "-dontobfuscate", "-dontoptimize"):
            add("info", ln.lstrip("-"), "%s is set" % ln, "In %s." % name,
                "Fine while debugging a crash; the release build is bigger (and, without obfuscation, easier to "
                "reverse-engineer). Remove it once the needed keep rules are in place.")


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


# ---------------------------------------------------------------- output

CAT_LABEL = {"annotation": "annotation (ignore)", "optional": "optional (ignore)", "desugar": "desugaring (ignore)",
             "jvm": "desktop Java (ignore if unused)", "support": "support library (update)",
             "own": "your code (fix build)", "dependency": "dependency (add or check)"}


def to_markdown(r, name):
    out = ["# R8 report: %s" % name, ""]
    if r["verdict"] == "nothing recognised":
        out.append("Nothing recognised. Pass the Gradle output of the failing release build (./gradlew "
                   ":app:assembleRelease 2>&1 | tee build.log), app/build/outputs/mapping/release/missing_rules.txt, a "
                   "crash stack trace, proguard-rules.pro or gradle.properties.")
        return "\n".join(out) + "\n"
    out.append("**Verdict:** %s." % r["verdict"])
    out.append("")
    if r["missing"]:
        out.append("| Missing class | Kind | Referenced from |")
        out.append("|---|---|---|")
        for m in r["missing"][:60]:
            ref = m["referenced_from"] or "-"
            if m["library"]:
                ref = "%s (%s)" % (m["library"], ref)
            out.append("| %s | %s | %s |" % (m["class"], CAT_LABEL[m["category"]], ref))
        if len(r["missing"]) > 60:
            out.append("| \u2026 %d more | | |" % (len(r["missing"]) - 60))
        out.append("")
    if r["findings"]:
        out.append("## Findings")
        out.append("")
        for i, f in enumerate(r["findings"], 1):
            out.append("### %d. %s (%s)" % (i, f["title"], f["severity"]))
            out.append("")
            if f["evidence"]:
                out.append(f["evidence"])
                out.append("")
            out.append("**Fix:** " + f["fix"])
            out.append("")
    if r["rules"]:
        out.append("## Add to proguard-rules.pro")
        out.append("")
        out.append("```proguard")
        out.extend(r["rules"])
        out.append("```")
        out.append("")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fix R8 missing-class errors and crashes after minify.")
    ap.add_argument("files", nargs="+", help="build log, missing_rules.txt, crash trace, proguard-rules.pro, gradle.properties")
    ap.add_argument("--app-package", default="", help="your app's package, e.g. com.tokomaju.pos (spots missing own classes)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    texts = []
    for path in args.files:
        if not os.path.isfile(path):
            sys.stderr.write("r8_doctor: %s: no such file\n" % path)
            return 2
        with open(path, encoding="utf-8", errors="replace") as f:
            texts.append((os.path.basename(path), f.read()))
    r = analyze(texts, args.app_package)
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r, ", ".join(args.files)))
    if r["verdict"] == "nothing recognised":
        return 2
    return 1 if any(f["severity"] in ("problem", "warning") for f in r["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
