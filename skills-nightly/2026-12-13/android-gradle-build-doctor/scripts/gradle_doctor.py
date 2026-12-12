#!/usr/bin/env python3
"""Explain why an Android Gradle build failed (native Android, Flutter, React Native) and how to fix it.

Reads the build output (`./gradlew assembleDebug`, `flutter build apk`, `npx react-native run-android`, CI logs)
and, optionally, project files: gradle-wrapper.properties, build.gradle(.kts), settings.gradle(.kts),
gradle.properties, gradle/libs.versions.toml, and the output of `./gradlew --version` or `java -version`.
It names the root cause first (JDK, Gradle, AGP and Kotlin versions that do not fit together, compileSdk and
minSdk demands of libraries, manifest merger, repositories, memory, signing, R8, NDK) and gives the fix with the
versions and paths from the project.

Usage:
  gradle_doctor.py build.log [gradle-wrapper.properties] [app/build.gradle.kts] [libs.versions.toml] [--json]
  ./gradlew assembleRelease 2>&1 | gradle_doctor.py -
Exit codes: 0 nothing to fix, 1 problems found, 2 no Gradle output or project file recognised.
"""
import argparse
import gzip
import json
import os
import re
import sys
from collections import OrderedDict

# AGP version -> minimum Gradle version (Android Gradle plugin release notes)
AGP_MIN_GRADLE = [((8, 11), "8.13"), ((8, 10), "8.11.1"), ((8, 9), "8.11.1"), ((8, 8), "8.10.2"), ((8, 7), "8.9"),
                  ((8, 6), "8.7"), ((8, 5), "8.7"), ((8, 4), "8.6"), ((8, 3), "8.4"), ((8, 2), "8.2"),
                  ((8, 0), "8.0"), ((7, 4), "7.5"), ((7, 3), "7.4"), ((7, 2), "7.3.3"), ((7, 1), "7.2"),
                  ((7, 0), "7.0")]
# Java version -> first Gradle version that can run on it (Gradle compatibility matrix)
JAVA_MIN_GRADLE = [(25, "9.1.0"), (24, "8.14"), (23, "8.10"), (22, "8.8"), (21, "8.5"), (20, "8.3"), (19, "7.6"),
                   (18, "7.5"), (17, "7.3"), (16, "7.0"), (15, "6.7"), (14, "6.3"), (13, "6.0"), (12, "5.4"),
                   (11, "5.0")]
# compileSdk -> first AGP version that supports it without warnings
SDK_MIN_AGP = [(35, "8.6.0"), (34, "8.1.1"), (33, "7.2.0")]

INSTALL_CODES = {
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "An app with the same applicationId but a different signing key is "
                                          "installed. Uninstall it: `adb uninstall <applicationId>`.",
    "INSTALL_FAILED_VERSION_DOWNGRADE": "The installed app has a higher versionCode. Uninstall it or raise "
                                        "versionCode.",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "The device or emulator is out of space. Free space or wipe the emulator "
                                           "data in Device Manager.",
    "INSTALL_FAILED_OLDER_SDK": "The device's Android version is below the app's minSdk. Use a newer device or "
                                "emulator.",
    "INSTALL_FAILED_NO_MATCHING_ABIS": "The APK has native libraries for other CPU types (for example arm64 only, "
                                       "on an x86_64 emulator). Use an arm64 emulator image or build for the device's "
                                       "ABI.",
    "INSTALL_PARSE_FAILED_NO_CERTIFICATES": "The APK is not signed. Build a signed variant or sign it with "
                                            "apksigner.",
    "INSTALL_FAILED_TEST_ONLY": "The APK is marked testOnly; install with `adb install -t` or build it with Gradle "
                                "instead of the Run button's test APK.",
}


class InputError(Exception):
    pass


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def min_gradle_for_agp(agp):
    t = vtuple(agp)[:2]
    for k, g in AGP_MIN_GRADLE:
        if t >= k:
            return g
    return None


def min_gradle_for_java(java):
    for j, g in JAVA_MIN_GRADLE:
        if java >= j:
            return g
    return None


def jdk_for_agp(agp):
    t = vtuple(agp)
    if not t:
        return None
    return 17 if t >= (8,) else 11 if t >= (7,) else 8


class D(dict):
    def __missing__(self, key):
        return "<%s>" % key


class Rule(object):
    def __init__(self, rid, prio, title, patterns, explain, fixes, sev="error", lines=False, post=None):
        self.id, self.prio, self.title, self.explain, self.fixes = rid, prio, title, explain, fixes
        self.sev, self.lines, self.post = sev, lines, post
        self.patterns = [re.compile(p) for p in patterns]


def _class_major(g, f, allm, text):
    java = int(g["major"]) - 44
    g["java"] = str(java)
    g["need_gradle"] = min_gradle_for_java(java) or "a newer version"


def _flutter_java(g, f, allm, text):
    if f.get("jdk"):
        g["java"] = str(f["jdk"])
        g["need_gradle"] = min_gradle_for_java(f["jdk"]) or "a newer version"


def _max_int(key):
    def post(g, f, allm, text):
        vals = [int(m.group(key)) for m in allm if m.group(key)]
        if vals:
            g[key] = str(max(vals))
    return post


def _agp_need(g, f, allm, text):
    g["need_gradle"] = min_gradle_for_agp(g.get("need")) or "the version in the AGP release notes"


def _kotlin_meta(g, f, allm, text):
    g["kotlin_now"] = f.get("kotlin") or "the version in the project"
    m = vtuple(g.get("meta"))
    g["kotlin_need"] = "%d.%d.0" % m[:2] if len(m) >= 2 else g.get("meta", "<version>")


def _ndk_need(g, f, allm, text):
    m = re.search(r'ndkVersion\s*=?\s*"(?P<v>[\d.]+)"', text or "")
    g["need"] = m.group("v") if m else "<the highest version listed>"


def _dup_class(g, f, allm, text):
    mods = g.get("m1", "") + " " + g.get("m2", "")
    g["kotlin_bom"] = "yes" if re.search(r"kotlin-stdlib-jdk[78]", mods) else ""


RULES = [
    # environment: JDK, Gradle, AGP, Kotlin
    Rule("agp_jdk", 1, "The Android Gradle plugin needs JDK %(need)s, but Gradle ran on JDK %(have)s",
         [r"Android Gradle plugin requires Java (?P<need>\d+) to run\. You are currently using Java (?P<have>\d+)"],
         "Gradle runs on one JDK (JAVA_HOME, the IDE's Gradle JDK or org.gradle.java.home) and every AGP version "
         "has a minimum: AGP 8.x needs JDK 17, AGP 7.x needs JDK 11.",
         ["Point Gradle at JDK %(need)s: Android Studio > Settings > Build, Execution, Deployment > Build Tools > "
          "Gradle > Gradle JDK (pick jbr-17 or another %(need)s+).",
          "Command line and CI: `export JAVA_HOME=/usr/lib/jvm/java-%(need)s-openjdk-amd64` (Linux) or "
          "`export JAVA_HOME=$(/usr/libexec/java_home -v %(need)s)` (macOS); GitHub Actions: `actions/setup-java` "
          "with `java-version: '%(need)s'`.",
          "Or pin it for the project in gradle.properties: `org.gradle.java.home=/path/to/jdk-%(need)s`.",
          "Flutter: `flutter config --jdk-dir=/path/to/jdk-%(need)s`, then `flutter doctor -v` shows the Java it uses.",
          "Check: `./gradlew --version` must show `JVM: %(need)s...`."]),
    Rule("class_major", 1, "Gradle %(gradle)s cannot run on Java %(java)s (class file major version %(major)s)",
         [r"Unsupported class file major version (?P<major>\d+)"],
         "Gradle compiles build scripts with the JDK it runs on; an older Gradle cannot read classes from a newer "
         "JDK. Java %(java)s needs Gradle %(need_gradle)s or later.",
         ["Either run Gradle on an older JDK (JDK 17 works with Gradle 7.3 and later, and with every AGP 8): set "
          "JAVA_HOME, the IDE's Gradle JDK, or `org.gradle.java.home` in gradle.properties.",
          "Or upgrade the wrapper: in gradle/wrapper/gradle-wrapper.properties set `distributionUrl=https\\://"
          "services.gradle.org/distributions/gradle-%(need_gradle)s-bin.zip` (check the AGP version still fits: "
          "AGP 8.x needs Gradle 8.x).",
          "Flutter: `flutter config --jdk-dir=/path/to/jdk-17` is usually the quickest fix."],
         post=_class_major),
    Rule("jdk_module", 1, "Old Gradle or plugin running on JDK 16 or later",
         [r"module java\.base does not \"opens (?P<pkg>java\.[\w.]+)\" to unnamed module"],
         "Gradle versions before 7.0 (and some old plugins) use JDK internals that JDK 16+ blocks.",
         ["Run the build with JDK 11 (set JAVA_HOME or the IDE's Gradle JDK), or upgrade the wrapper to Gradle 7.3+ "
          "together with AGP 7.x/8.x."]),
    Rule("flutter_java_gradle", 1, "Flutter's Java is too new for the project's Gradle version",
         [r"Your project's Gradle version is incompatible with the Java version that Flutter is using for Gradle"],
         "Flutter runs Gradle with the JDK bundled with Android Studio (or `flutter config --jdk-dir`); the project's "
         "Gradle wrapper is too old for it.",
         ["Upgrade android/gradle/wrapper/gradle-wrapper.properties to Gradle %(need_gradle)s or later, and AGP in "
          "android/settings.gradle to a version that supports it.",
          "Or point Flutter at JDK 17: `flutter config --jdk-dir=/path/to/jdk-17`."], post=_flutter_java),
    Rule("min_gradle", 1, "AGP needs Gradle %(need)s, the wrapper uses Gradle %(have)s",
         [r"Minimum supported Gradle version is (?P<need>\d+(?:\.\d+)*)\. Current version is (?P<have>\d+(?:\.\d+)*)"],
         "Each Android Gradle plugin version needs a minimum Gradle version.",
         ["In gradle/wrapper/gradle-wrapper.properties set `distributionUrl=https\\://services.gradle.org/"
          "distributions/gradle-%(need)s-bin.zip` (or run `./gradlew wrapper --gradle-version %(need)s` from a "
          "working setup).",
          "Then check the JDK: Gradle %(need)s with AGP 8.x needs JDK 17."]),
    Rule("agp_for_dependency", 2, "A library needs Android Gradle plugin %(need)s, the build uses %(have)s",
         [r"Dependency '(?P<dep>[^']+)' requires Android Gradle plugin (?P<need>\d+(?:\.\d+)*) or higher\. This build "
          r"currently uses Android Gradle plugin (?P<have>\d+(?:\.\d+)*)"],
         "Newer AndroidX and Google libraries declare the minimum AGP they were built for.",
         ["Upgrade AGP to %(need)s or later (in libs.versions.toml `agp = \"%(need)s\"`, or the "
          "`com.android.application` plugin version), then the wrapper to Gradle %(need_gradle)s or later.",
          "Or keep AGP and pin `%(dep)s` to an older version that the current AGP supports."], post=_agp_need),
    Rule("compile_sdk", 2, "Libraries need compileSdk %(need)s, the app compiles against %(have)s",
         [r"Dependency '(?P<dep>[^']+)' requires libraries and applications that depend on it to compile against "
          r"version (?P<need>\d+) or later of the Android APIs\. (?P<module>\S+) is currently compiled against "
          r"android-(?P<have>\d+)"],
         "compileSdk only decides which APIs the code can see; raising it does not change targetSdk or minSdk, so "
         "app behaviour on devices stays the same.",
         ["Set `compileSdk = %(need)s` in the android block of the module's build file (Flutter: replace "
          "`compileSdk = flutter.compileSdkVersion` with %(need)s, or upgrade Flutter).",
          "compileSdk 35 needs AGP 8.6.0 or later, compileSdk 34 needs AGP 8.1.1 or later; install the platform: "
          "`sdkmanager \"platforms;android-%(need)s\"`.",
          "Or pin the libraries to older versions that still build against %(have)s."], post=_max_int("need")),
    Rule("kotlin_metadata", 2, "A library was built with Kotlin %(meta)s, the project compiles with Kotlin %(expected)s",
         [r"The binary version of its metadata is (?P<meta>\d+\.\d+(?:\.\d+)?), expected version is "
          r"(?P<expected>\d+\.\d+(?:\.\d+)?)",
          r"Your project requires a newer version of the Kotlin Gradle plugin"],
         "The Kotlin compiler can only read library metadata up to one version newer than itself. A dependency "
         "(often kotlin-stdlib pulled in by a newer library) is ahead of the project's Kotlin Gradle plugin. The "
         "`e:` compile errors that follow are a consequence; fix this first.",
         ["Raise the Kotlin Gradle plugin to %(kotlin_need)s or later: the `org.jetbrains.kotlin.android` plugin "
          "version (settings.gradle or libs.versions.toml `kotlin = ...`), or `ext.kotlin_version` in older "
          "projects. The project now uses %(kotlin_now)s.",
          "Kotlin 2.x needs Gradle 7.6.3+ and AGP 7.1.3+; check KSP/kapt and Compose compiler versions move "
          "with it.",
          "Or find which library brings the newer stdlib (`./gradlew :app:dependencies --configuration "
          "releaseRuntimeClasspath | grep kotlin-stdlib`) and pin it to an older version."], post=_kotlin_meta),
    Rule("ksp_version", 2, "KSP %(ksp)s does not match Kotlin %(kotlin)s",
         [r"ksp-(?P<ksp>\S+?) is too old for kotlin-(?P<kotlin>\d+(?:\.\d+)*)"],
         "KSP 1 versions are tied to one Kotlin version: the part before the dash must equal the Kotlin version.",
         ["Set the `com.google.devtools.ksp` plugin to the KSP release for Kotlin %(kotlin)s (its version starts "
          "with `%(kotlin)s-`), or set Kotlin back to the version KSP %(ksp)s was built for."]),
    Rule("jvm_target", 2, "Java and Kotlin compile for different JVM targets (%(java_t)s vs %(kt_t)s)",
         [r"Inconsistent JVM-target compatibility detected for tasks '(?P<java_task>[^']+)' \((?P<java_t>[\d.]+)\) "
          r"and '(?P<kt_task>[^']+)' \((?P<kt_t>[\d.]+)\)",
          r"'(?P<java_task>\w+)' task \(current target is (?P<java_t>[\d.]+)\) and '(?P<kt_task>\w+)' task "
          r"\(current target is (?P<kt_t>[\d.]+)\)"],
         "compileOptions (Java) and kotlinOptions/jvmTarget (Kotlin) must name the same Java version.",
         ["In the module's android block set both to 17: `compileOptions { sourceCompatibility = "
          "JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }` and `kotlinOptions { jvmTarget = "
          "\"17\" }`, or use `kotlin { jvmToolchain(17) }`.",
          "If the task belongs to a library module (a Flutter or React Native plugin), upgrade that plugin; it was "
          "written for an older AGP."]),
    Rule("namespace", 2, "A module has no namespace (required since AGP 8)",
         [r"Namespace not specified\. (?:Please specify|Specify) a namespace in the module's build(?:\.gradle)? "
          r"file(?::| like so:)? ?(?P<file>\S+build\.gradle(?:\.kts)?)?"],
         "AGP 8 no longer reads the package from AndroidManifest.xml; every module needs `namespace` in its "
         "android block.",
         ["Add `namespace = \"<the applicationId or package>\"` to the android block of %(file)s.",
          "If that file is inside .pub-cache or node_modules, it belongs to a Flutter or React Native plugin: "
          "upgrade the plugin (`flutter pub upgrade` / `npm update <package>`); patching the cache is lost on the "
          "next install."]),
    Rule("package_attr", 2, "AndroidManifest.xml still sets package=\"%(pkg)s\"",
         [r"Incorrect package=\"(?P<pkg>[^\"]+)\" found in source AndroidManifest\.xml: (?P<file>\S+?)\.? Setting"],
         "Since AGP 8 the package attribute in the source manifest is an error.",
         ["Remove `package=\"%(pkg)s\"` from %(file)s and put `namespace = \"%(pkg)s\"` in the module's android "
          "block."]),
    Rule("buildconfig", 3, "BuildConfig is turned off (AGP 8 default)",
         [r"contains custom BuildConfig fields, but the feature is disabled",
          r"Unresolved reference:? '?BuildConfig'?"],
         "AGP 8 stopped generating BuildConfig by default.",
         ["Add `buildFeatures { buildConfig = true }` to the module's android block."]),
    # SDK, NDK
    Rule("sdk_location", 1, "The Android SDK location is not set",
         [r"SDK location not found"],
         "Gradle needs the Android SDK path from local.properties or ANDROID_HOME.",
         ["Create local.properties in the project root with `sdk.dir=/home/<you>/Android/Sdk` (macOS: "
          "`/Users/<you>/Library/Android/sdk`, Windows: `C\\:\\\\Users\\\\<you>\\\\AppData\\\\Local\\\\Android\\\\Sdk`), "
          "or set ANDROID_HOME. On CI use the SDK setup step of the runner."]),
    Rule("licences", 1, "Android SDK licences are not accepted",
         [r"some licen[cs]es have not been accepted"],
         "Gradle tried to download SDK packages and needs the licences accepted first.",
         ["Run `yes | sdkmanager --licenses` (Flutter: `flutter doctor --android-licenses`), then build again."]),
    Rule("sdk_missing", 2, "An Android SDK package is missing",
         [r"Failed to find target with hash string '(?P<pkg>[^']+)'",
          r"Failed to find Build Tools revision (?P<pkg>\d+(?:\.\d+)*)",
          r"Failed to install the following (?:Android )?SDK (?:components|packages)[^:]*:\s*(?P<pkg>\S+)"],
         "The SDK platform or build tools the module asks for are not installed and could not be downloaded.",
         ["Install it: `sdkmanager \"%(pkg)s\"` (platforms use `platforms;android-NN`, build tools "
          "`build-tools;NN.0.0`), or let Android Studio's SDK Manager do it."]),
    Rule("ndk_flutter", 2, "Flutter plugins need Android NDK %(need)s, the app uses %(have)s",
         [r"Your project is configured with Android NDK (?P<have>\d+(?:\.\d+)*), but the following plugin\(s\) depend on "
          r"a different Android NDK version"],
         "NDK versions are backward compatible, so the app must use the highest version any plugin asks for.",
         ["In android/app/build.gradle (or .kts) set `ndkVersion = \"%(need)s\"` inside the android block (replace "
          "`ndkVersion = flutter.ndkVersion`).",
          "Install it if needed: `sdkmanager \"ndk;%(need)s\"`."], post=_ndk_need),
    Rule("ndk_missing", 2, "The NDK the build asks for is not installed",
         [r"No version of NDK matched the requested version (?P<need>\d+(?:\.\d+)*)",
          r"NDK at (?P<path>\S+) did not have a source\.properties file", r"NDK not configured"],
         "A module with native code (or a plugin) pins an NDK version that is not in the SDK folder.",
         ["Install it: `sdkmanager \"ndk;%(need)s\"`, or set `ndkVersion` in the android block to a version that is "
          "installed (ls $ANDROID_HOME/ndk).",
          "A folder without source.properties is a broken download: delete it and install again."]),
    Rule("cmake_missing", 2, "CMake %(ver)s is not installed",
         [r"CMake '(?P<ver>[\d.]+)' was not found"],
         "externalNativeBuild asks for a CMake version that is not in the SDK.",
         ["Install it: `sdkmanager \"cmake;%(ver)s\"`, or change `version` in externalNativeBuild.cmake."]),
    # repositories and dependencies
    Rule("plugin_not_found", 2, "Gradle could not find the plugin %(plugin)s",
         [r"Plugin \[id: '(?P<plugin>[^']+)'(?:, version: '(?P<ver>[^']+)')?[^\]]*\] was not found in any of the "
          r"following sources",
          r"Plugin with id '(?P<plugin>[^']+)' not found"],
         "The plugin is not in the repositories Gradle searches for plugins, the version does not exist, or the "
         "build ran offline.",
         ["settings.gradle(.kts) must list `pluginManagement { repositories { google(); mavenCentral(); "
          "gradlePluginPortal() } }` (Android plugins are on google()).",
          "Check the version %(ver)s exists, and that the build is not in offline mode.",
          "With the old `apply plugin:` style the plugin's classpath must be in the root buildscript "
          "dependencies."]),
    Rule("repo_settings", 2, "A repository is declared in a build file but settings.gradle forbids it",
         [r"Build was configured to prefer settings repositories over project repositories but repository "
          r"'(?P<repo>[^']+)' was added by build file '(?P<file>[^']+)'"],
         "dependencyResolutionManagement in settings.gradle is set to FAIL_ON_PROJECT_REPOS.",
         ["Move the repository from %(file)s into `dependencyResolutionManagement { repositories { ... } }` in "
          "settings.gradle(.kts), or set `repositoriesMode.set(RepositoriesMode.PREFER_SETTINGS)`."]),
    Rule("jcenter", 3, "The build still downloads from JCenter",
         [r"jcenter\.bintray\.com"],
         "JCenter is no longer maintained and often fails or times out; libraries only published there need a "
         "replacement.",
         ["Remove `jcenter()` from settings.gradle and build.gradle; keep google() and mavenCentral().",
          "For each library that then fails, use a newer version from Maven Central or replace the library."]),
    Rule("dep_not_found", 3, "Dependencies could not be found: %(dep)s",
         [r"Could not find (?P<dep>[\w.\-]+:[\w.\-]+:[\w.\-+]+?)\.(?=\s)",
          r"Could not resolve (?P<dep>[\w.\-]+:[\w.\-]+:[\w.\-+]+?)\.(?=\s)"],
         "No repository in the list has this group:name:version. Usually a missing repository (JitPack for "
         "com.github.* libraries, a company Maven), a version that does not exist, or a library that was only "
         "on JCenter.",
         ["For `com.github.*` libraries add JitPack to `dependencyResolutionManagement.repositories` in "
          "settings.gradle: `maven { url = uri(\"https://jitpack.io\") }`.",
          "Check the exact version exists in the repository (a typo or a removed release fails the same way).",
          "See every repository Gradle tried in the `Searched in the following locations` lines; run "
          "`./gradlew :app:dependencies --refresh-dependencies` after fixing."]),
    Rule("dep_auth", 3, "A Maven repository refused the credentials (HTTP %(code)s)",
         [r"Received status code (?P<code>40[13]) from server"],
         "A private repository (GitHub Packages, a company Nexus or Artifactory) needs a user and token.",
         ["Put the credentials in ~/.gradle/gradle.properties (not in the project) and read them in the repository's "
          "`credentials { username = ...; password = ... }` block; GitHub Packages needs a token with read:packages."]),
    Rule("dep_offline", 3, "Gradle is in offline mode and the dependency is not cached",
         [r"No cached version of (?P<dep>\S+) available for offline mode"],
         "Offline mode only works with dependencies downloaded before.",
         ["Turn offline mode off (remove `--offline`, or the toggle in Android Studio's Gradle panel) and build once "
          "with network."]),
    Rule("tls_proxy", 2, "Java does not trust the HTTPS certificate of a proxy or repository",
         [r"PKIX path building failed", r"unable to find valid certification path to requested target"],
         "A company proxy or antivirus that inspects HTTPS presents its own certificate, which the JDK Gradle runs on "
         "does not trust.",
         ["Import the company CA into that JDK: `keytool -importcert -cacerts -alias company-ca -file company-ca.crt` "
          "(JDK 9+, run as administrator), or set `systemProp.javax.net.ssl.trustStore` in gradle.properties.",
          "Proxy settings go in gradle.properties: `systemProp.https.proxyHost` and `systemProp.https.proxyPort`."]),
    Rule("wrapper_download", 2, "The Gradle wrapper could not download Gradle",
         [r"Could not install Gradle distribution from '(?P<url>[^']+)'",
          r"(?:UnknownHostException|ConnectException|SocketTimeoutException)[^\n]{0,80}services\.gradle\.org"],
         "The first build downloads the Gradle version in gradle-wrapper.properties.",
         ["Check network and proxy (`systemProp.https.proxyHost` in ~/.gradle/gradle.properties), or download the "
          "zip once and point `distributionUrl` at a reachable mirror or file.",
          "An interrupted download leaves a broken folder in ~/.gradle/wrapper/dists/: delete that version's folder "
          "and try again."]),
    # memory and dex
    Rule("oom", 2, "The Gradle or Kotlin daemon ran out of memory",
         [r"OutOfMemoryError: (?P<kind>Java heap space|Metaspace|GC overhead limit exceeded)",
          r"Gradle build daemon disappeared unexpectedly", r"garbage collector is thrashing",
          r"Not enough memory to run compilation", r"JVM heap space is exhausted"],
         "The default daemon heap is too small for larger apps, kapt and R8, or the machine itself ran out of RAM "
         "and killed the daemon.",
         ["In gradle.properties set `org.gradle.jvmargs=-Xmx4g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` "
          "(now: %(jvmargs)s) and `kotlin.daemon.jvmargs=-Xmx2g`.",
          "On small CI machines also set `org.gradle.workers.max=2` and stop other daemons: `./gradlew --stop`.",
          "If the machine has less than 8 GB RAM, close emulators and IDE instances during release builds."]),
    Rule("dex_limit", 3, "The app has more than 65,536 methods and minSdk is below 21",
         [r"Cannot fit requested classes in a single dex file \(# methods: (?P<n>\d+) > 65536\)",
          r"The number of method references in a \.dex file cannot exceed 64K"],
         "Below API 21 an app needs multidex set up explicitly; from minSdk 21 it is automatic.",
         ["Raise `minSdk` to 21 or later (devices older than Android 5 are almost gone), or keep it and add "
          "`multiDexEnabled = true` in defaultConfig plus `implementation(\"androidx.multidex:multidex:2.0.1\")`.",
          "Enabling R8 (`isMinifyEnabled = true`) in release also removes unused methods."]),
    Rule("duplicate_class", 3, "The same class comes from two libraries: %(cls)s",
         [r"Duplicate class (?P<cls>\S+) found in modules (?P<m1>.+?) and (?P<m2>.+?\))"],
         "Two dependencies contain the same class, often an old and a new artifact of one library (support vs "
         "AndroidX, kotlin-stdlib-jdk8 vs kotlin-stdlib, two versions of a protobuf or guava).",
         ["kotlin-stdlib-jdk7/jdk8 duplicates: align Kotlin artifacts with "
          "`implementation(platform(\"org.jetbrains.kotlin:kotlin-bom:<kotlin version>\"))`, or raise the Kotlin "
          "plugin to 1.8+ everywhere.",
          "Otherwise find who brings each module: `./gradlew :app:dependencies --configuration debugRuntimeClasspath`, "
          "then remove one with `exclude(group = \"...\", module = \"...\")` or align versions."], post=_dup_class),
    Rule("dup_native_lib", 3, "Two dependencies ship the same file %(path)s",
         [r"(?P<n>\d+) files found with path '(?P<path>[^']+)'"],
         "Two libraries package the same native library or resource file.",
         ["For .so files: `packaging { jniLibs { pickFirsts += \"%(path)s\" } }`; for META-INF files: "
          "`packaging { resources { excludes += \"%(path)s\" } }` (older AGP: `packagingOptions`)."]),
    # release: R8, signing, lint
    Rule("r8_missing", 3, "R8 stopped on missing classes",
         [r"Missing classes detected while running R8", r"R8: Missing class (?P<cls>\S+)"],
         "A library refers to classes that are not in the app (often annotations such as errorprone or "
         "javax.annotation that are only needed at compile time). Since AGP 8 this is an error.",
         ["Open build/outputs/mapping/release/missing_rules.txt; it holds `-dontwarn` lines for each missing class. "
          "Copy them into app/proguard-rules.pro if the classes are not needed at runtime (annotations are not).",
          "If a missing class is needed at runtime, add the library that contains it instead."]),
    Rule("sign_missing", 3, "The release keystore file was not found",
         [r"Keystore file '(?P<ks>[^']+)' not found for signing config '(?P<cfg>[^']+)'"],
         "The signing config points at a keystore path that does not exist on this machine.",
         ["`storeFile` is resolved relative to the app module folder: check %(ks)s exists (CI: decode the keystore "
          "from a secret into that path before the build).",
          "Flutter and React Native read the path from key.properties / gradle.properties; check the property "
          "name matches build.gradle."]),
    Rule("sign_password", 3, "The keystore password, key alias or key password is wrong",
         [r"Keystore was tampered with, or password was incorrect", r"Cannot recover key",
          r"No key with alias '(?P<alias>[^']+)' found in keystore"],
         "The values in the signing config do not open this keystore.",
         ["List the keystore to check the password and alias: `keytool -list -v -keystore <file>`.",
          "storePassword opens the file, keyAlias names the key inside, keyPassword opens that key (often the same "
          "as storePassword for PKCS12 keystores). Fix them in key.properties, gradle.properties or the CI "
          "secrets."]),
    Rule("sign_null", 3, "The signing config has no keystore path (key.properties not loaded)",
         [r"path may not be null or empty string\. path='null'"],
         "build.gradle reads storeFile from a properties file that was not found or has another key name.",
         ["Check the properties file exists where build.gradle loads it (Flutter: android/key.properties) and has "
          "`storeFile=`, `storePassword=`, `keyAlias=`, `keyPassword=`; on CI create it from secrets before the "
          "build."]),
    Rule("lint_fatal", 4, "Release build stopped by lint errors",
         [r"Lint found fatal errors while assembling a release target", r"Lint found errors in the project; "
                                                                         r"aborting build"],
         "lintVital checks release builds for errors that would break the app on devices.",
         ["Open the report (app/build/reports/lint-results-release-fatal.html or the path in the log) and fix the "
          "listed errors.",
          "Only if the errors are known false positives: `lint { checkReleaseBuilds = false }` or a baseline "
          "(`lint { baseline = file(\"lint-baseline.xml\") }`)."]),
    # resources and manifest
    Rule("aapt_lstar", 2, "resource android:attr/lStar not found: compileSdk is below 31",
         [r"resource android:attr/lStar not found"],
         "androidx.core 1.7+ uses lStar, which only exists in API 31 and later.",
         ["Raise compileSdk to 31 or later in every module, including plugins (Flutter: upgrade the plugin that "
          "still uses an old compileSdk); or force an older androidx.core in the app."]),
    Rule("aapt", 4, "Resource linking failed: %(msg)s",
         [r"AAPT: error: (?P<msg>[^\n]+)$", r"^ERROR: ?(?P<file>\S+\.xml):(?P<line>\d+): AAPT: (?P<msg>.+)$"],
         "A resource file refers to something that does not exist, or has invalid XML.",
         ["Open the file and line in the message; a missing `@drawable`, `@string` or style is usually a typo, a "
          "resource only in another build type or flavour, or a library that was removed."], lines=True),
    Rule("manifest_minsdk", 2, "A library needs minSdk %(need)s, the app has %(have)s",
         [r"uses-sdk:minSdkVersion (?P<have>\d+) cannot be smaller than version (?P<need>\d+) declared in library "
          r"\[(?P<lib>[^\]]+)\]"],
         "The library uses APIs that do not exist below its minSdk.",
         ["Raise `minSdk = %(need)s` in defaultConfig of the app module (Flutter: replace `flutter.minSdkVersion` "
          "with %(need)s in android/app/build.gradle; React Native: `minSdkVersion` in android/build.gradle).",
          "Or use an older version of %(lib)s; `tools:overrideLibrary` only hides the error and can crash on old "
          "devices."], post=_max_int("need")),
    Rule("manifest_exported", 2, "android:exported is missing on %(el)s",
         [r"android:exported needs to be explicitly specified for element <(?P<el>[^>]+)>"],
         "Apps targeting Android 12 (API 31) and later must set android:exported on every activity, service and "
         "receiver with an intent filter.",
         ["Add `android:exported=\"true\"` to the launcher activity and to components other apps must reach, "
          "`android:exported=\"false\"` to the rest.",
          "If the element comes from a library (the merged manifest shows its source), upgrade that library."]),
    Rule("manifest_attr", 3, "Two manifests set %(attr)s to different values",
         [r"Attribute (?P<attr>[\w@:#.]+) value=\((?P<v1>[^)]*)\) from (?P<from>.+?) is also present at "
          r"(?P<at>.+?) value=\((?P<v2>[^)]*)\)"],
         "The manifest merger cannot choose between two values.",
         ["appComponentFactory with android.support classes means the old Support Library and AndroidX are mixed: "
          "set `android.useAndroidX=true` and `android.enableJetifier=true` in gradle.properties, or upgrade the "
          "library that still uses android.support.",
          "Otherwise add `tools:replace=\"android:<attribute>\"` to the element in the app's AndroidManifest.xml "
          "(with `xmlns:tools=\"http://schemas.android.com/tools\"` on the manifest tag)."]),
    Rule("manifest_generic", 5, "Manifest merger failed",
         [r"Manifest merger failed"],
         "The real messages are printed above the failure, or in the merged manifest report.",
         ["Search the log for `Error:` lines above `Manifest merger failed`, or open "
          "app/build/outputs/logs/manifest-merger-debug-report.txt (Android Studio: Merged Manifest tab)."]),
    # code
    Rule("kapt", 4, "Annotation processing (kapt) failed",
         [r"Execution failed for task '(?P<task>[^']*:kapt\w*Kotlin)'",
          r"does not export com\.sun\.tools\.javac\.\w+ to unnamed module"],
         "kapt hides the real error: it is in the `e: [kapt]` or `error:` lines above, usually a Room, Hilt or Dagger "
         "error in your code, or a kapt version too old for the JDK.",
         ["Read the first `error:` line above the failure; run `./gradlew :app:kaptDebugKotlin --stacktrace` for "
          "more.",
          "`does not export com.sun.tools.javac`: the Kotlin plugin is too old for this JDK; upgrade Kotlin, or move "
          "Room/Hilt to KSP."]),
    Rule("v1_embedding", 2, "The Flutter app still uses the removed v1 Android embedding",
         [r"Build failed due to use of deleted Android v1 embedding"],
         "Flutter removed the v1 embedding; old projects must migrate MainActivity and the manifest.",
         ["MainActivity must extend `io.flutter.embedding.android.FlutterActivity`; remove "
          "`android:name=\"io.flutter.app.FlutterApplication\"` from <application>; add `<meta-data "
          "android:name=\"flutterEmbedding\" android:value=\"2\" />` inside <application>."]),
    Rule("flutter_imperative", 6, "The Flutter Gradle plugin is applied the old way",
         [r"applying Flutter's (?:main|app_plugin_loader) Gradle plugin imperatively"],
         "Flutter now expects the declarative plugins block; the old `apply from:` style is deprecated.",
         ["Follow Flutter's migration: move AGP and Kotlin versions into the plugins block of "
          "android/settings.gradle and use `id \"dev.flutter.flutter-gradle-plugin\"` in android/app/build.gradle."],
         sev="warning"),
    Rule("rn_node_modules", 1, "node_modules is missing or incomplete",
         [r"Included build '(?P<path>[^']*node_modules[^']*)' does not exist",
          r"Could not read script '(?P<path>[^']*node_modules[^']*)' as it does not exist"],
         "React Native's Gradle setup loads its plugin and scripts from node_modules.",
         ["Run `npm install` (or `yarn`) in the project root, then build again; on CI install JavaScript "
          "dependencies before Gradle."]),
    Rule("cache", 5, "Gradle's cache or a download is corrupted",
         [r"zip END header not found", r"Could not read workspace metadata from (?P<path>\S+)",
          r"Corrupted (?:file|cache|zip)", r"Could not open \w+ generic class cache"],
         "An interrupted download or a crash left a broken file in ~/.gradle.",
         ["Stop daemons and remove the broken part: `./gradlew --stop`, then delete the folder named in the message "
          "(or ~/.gradle/caches/transforms-*); build again with `--refresh-dependencies`."]),
    Rule("lock", 5, "Another Gradle process holds a lock",
         [r"Timeout waiting to lock", r"It is currently in use by another Gradle instance"],
         "Two builds (IDE sync and a terminal build, or two CI jobs on one cache) ran at once.",
         ["Wait for the other build or stop it: `./gradlew --stop`; on CI do not share ~/.gradle between parallel "
          "jobs without a cache action."]),
    Rule("install", 6, "Installing the app on the device failed: %(code)s",
         [r"(?P<code>INSTALL_FAILED_\w+|INSTALL_PARSE_FAILED_\w+)"],
         "The APK was built; the device refused it.",
         ["%(install_fix)s"]),
]

KOTLIN_ERR = re.compile(r"^e: (?:file://)?(?P<file>/?[^\s:]+?\.kts?)(?::(?P<line>\d+):(?P<col>\d+)| ?\((?P<line2>\d+), "
                        r"?(?P<col2>\d+)\)):? (?P<msg>.+)$")
JAVA_ERR = re.compile(r"^(?P<file>\S+\.java):(?P<line>\d+): error: (?P<msg>.+)$")
TASK_RE = re.compile(r"Execution failed for task '(?P<task>[^']+)'")
LOG_HINT = re.compile(r"BUILD FAILED|BUILD SUCCESSFUL|FAILURE: Build|\* What went wrong|> Task :|Gradle task \w+ "
                      r"failed|Running Gradle task|Execution failed for task|Could not resolve|gradlew|"
                      r"error Failed to install the app|^Gradle \d|^JVM:|openjdk version|java version", re.M)


def open_text(path):
    if path == "-":
        data = sys.stdin.buffer.read()
    else:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except (IOError, OSError) as e:
            raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    return data.decode("utf-8", "replace")


def clean_lines(text):
    out = []
    for raw in text.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw)
        line = line.strip().strip("\u2502|").strip()
        out.append(line)
    return out


def flatten(lines):
    parts = []
    for line in lines:
        s = re.sub(r"^(?:>\s*)+", "", line).strip()
        if s:
            parts.append(s)
    return " ".join(parts)


def file_kind(name, text):
    base = os.path.basename(name)
    if "distributionUrl" in text:
        return "wrapper"
    if base.endswith(".toml") or re.search(r"^\[versions\]", text, re.M):
        return "toml"
    if base.endswith((".gradle", ".gradle.kts")) or (re.search(r"^\s*(?:android|plugins|dependencies|buildscript|"
                                                               r"pluginManagement)\s*\{", text, re.M)
                                                     and not LOG_HINT.search(text)):
        return "build"
    if base == "gradle.properties" or (re.search(r"^(?:org\.gradle\.|android\.)\S+=", text, re.M)
                                       and not LOG_HINT.search(text)):
        return "properties"
    return "log"


def gather_facts(files):
    f = {"sources": {}}

    def put(key, val, src):
        if val and key not in f:
            f[key] = val
            f["sources"][key] = src

    for name, kind, text in files:
        src = os.path.basename(name) if name != "-" else "stdin"
        if kind == "wrapper":
            m = re.search(r"gradle-(\d+(?:\.\d+)+(?:-rc-\d+)?)-(?:all|bin)\.zip", text)
            put("gradle", m and m.group(1), src)
        if kind in ("build", "toml"):
            for rx in (r"com\.android\.tools\.build:gradle:([\d.]+)",
                       r"id[ (]+[\"']com\.android\.(?:application|library)[\"']\)?\s+version\s+[\"']([\d.]+)",
                       r"^\s*(?:agp|androidGradlePlugin|android-gradle-plugin|androidGradle)\s*=\s*\"([\d.]+)\""):
                m = re.search(rx, text, re.M)
                put("agp", m and m.group(1), src)
            for rx in (r"id[ (]+[\"']org\.jetbrains\.kotlin\.android[\"']\)?\s+version\s+[\"']([\d.]+)",
                       r"kotlin_version\s*=\s*[\"']([\d.]+)", r"kotlin-gradle-plugin:([\d.]+)",
                       r"^\s*kotlin\s*=\s*\"([\d.]+)\""):
                m = re.search(rx, text, re.M)
                put("kotlin", m and m.group(1), src)
            for key in ("compileSdk", "minSdk", "targetSdk"):
                m = re.search(r"\b%s(?:Version)?\s*(?:=\s*|\(\s*|\s+)(\d+)" % key, text)
                put(key, m and int(m.group(1)), src)
            m = re.search(r"ndkVersion\s*=?\s*[\"']([\d.]+)", text)
            put("ndk", m and m.group(1), src)
            if re.search(r"^\s*jcenter\(\)", text, re.M):
                f.setdefault("jcenter", []).append(src)
            if re.search(r"^\s*android\s*\{", text, re.M) and kind == "build":
                f.setdefault("android_modules", []).append(src)
                if not re.search(r"\bnamespace\s*=?\s*[\"']", text):
                    f.setdefault("no_namespace", []).append(src)
            jt = re.search(r"targetCompatibility\s*=?\s*JavaVersion\.VERSION_(\w+)", text)
            kt = re.search(r"jvmTarget\s*=?\s*[\"']?(?:JvmTarget\.JVM_)?([\d.]+)", text)
            if jt and kt and not re.search(r"jvmToolchain", text):
                java_t = jt.group(1).replace("_", ".")
                if java_t.replace("1.", "", 1) != kt.group(1).replace("1.", "", 1):
                    f.setdefault("jvm_mismatch", []).append((src, java_t, kt.group(1)))
        if kind == "properties":
            m = re.search(r"^org\.gradle\.jvmargs\s*=\s*(.+)$", text, re.M)
            put("jvmargs", m and m.group(1).strip(), src)
            m = re.search(r"^org\.gradle\.java\.home\s*=\s*(.+)$", text, re.M)
            put("java_home", m and m.group(1).strip(), src)
        if kind == "log":
            m = re.search(r"^-*\s*Gradle (\d+(?:\.\d+)+)\s*$", text, re.M)
            put("gradle", m and m.group(1), src)
            for rx in (r"^JVM:\s+(\d+)(?:\.(\d+))?", r"(?:openjdk|java) version \"(\d+)(?:\.(\d+))?",
                       r"You are currently using Java (\d+)()", r"Java version .*?\(build (\d+)(?:\.(\d+))?"):
                m = re.search(rx, text, re.M)
                if m:
                    major = int(m.group(1))
                    if major == 1 and m.group(2):
                        major = int(m.group(2))
                    put("jdk", major, src)
            m = re.search(r"This build currently uses Android Gradle plugin (\d+(?:\.\d+)*)", flatten(clean_lines(text)))
            put("agp", m and m.group(1), src)
            m = re.search(r"Current version is (\d+(?:\.\d+)*)", text)
            put("gradle", m and m.group(1), src)
            if re.search(r"flutter|Running Gradle task '|Flutter Fix", text, re.I):
                f.setdefault("tool", "Flutter")
            elif re.search(r"react-native|reactNativeDevServerPort|node_modules/@react-native", text):
                f.setdefault("tool", "React Native")
    return f


def analyse_files(paths):
    files = []
    for p in paths:
        text = open_text(p)
        files.append((p, file_kind(p, text), text))
    return analyse(files)


def analyse(files):
    facts = gather_facts(files)
    logs = [(n, t) for n, k, t in files if k == "log"]
    recognised = [n for n, k, t in files if k != "log"]
    found = []
    tasks = []
    status = None
    code_errors = []
    for name, text in logs:
        lines = clean_lines(text)
        flat = flatten(lines)
        if LOG_HINT.search(text):
            recognised.append(name)
        if re.search(r"BUILD SUCCESSFUL", text) and not re.search(r"BUILD FAILED|FAILURE:", text):
            status = status or "successful"
        if re.search(r"BUILD FAILED|FAILURE: Build|Gradle task \w+ failed|error Failed to install the app", text):
            status = "failed"
        for m in TASK_RE.finditer(flat):
            if m.group("task") not in tasks:
                tasks.append(m.group("task"))
        for line in lines:
            m = KOTLIN_ERR.match(line)
            if m:
                code_errors.append({"lang": "Kotlin", "file": m.group("file"),
                                    "line": int(m.group("line") or m.group("line2")), "message": m.group("msg")})
                continue
            m = JAVA_ERR.match(line)
            if m:
                code_errors.append({"lang": "Java", "file": m.group("file"), "line": int(m.group("line")),
                                    "message": m.group("msg")})
        for rule in RULES:
            matches = []
            if rule.lines:
                for line in lines:
                    for rx in rule.patterns:
                        m = rx.search(line)
                        if m:
                            matches.append(m)
                            break
            else:
                for rx in rule.patterns:
                    matches += list(rx.finditer(flat))
            if matches:
                found.append((rule, matches, name, flat))
    if not recognised:
        raise InputError("No Gradle build output or Android project file recognised in %s. Expected the output of "
                         "`./gradlew assembleDebug` (or `flutter build apk`, `npx react-native run-android`), "
                         "gradle-wrapper.properties, build.gradle(.kts), settings.gradle, gradle.properties or "
                         "libs.versions.toml." % ", ".join(n for n, k, t in files))
    return build(facts, found, tasks, status, code_errors, files)


def make_finding(rule, matches, facts, flat):
    g = D()
    for k in ("gradle", "agp", "kotlin", "jdk", "jvmargs"):
        if facts.get(k):
            g[k] = str(facts[k])
    if "jvmargs" not in g:
        g["jvmargs"] = "not set, so Gradle uses its default of 512 MB"
    for m in reversed(matches):
        for k, v in m.groupdict().items():
            if v:
                g[k] = v
    first = matches[0].groupdict()
    for k, v in first.items():
        if v:
            g[k] = v
    if rule.post:
        rule.post(g, facts, matches, flat)
    if rule.id == "dep_not_found":
        deps = []
        for m in matches:
            if m.group("dep") not in deps:
                deps.append(m.group("dep"))
        g["dep"] = ", ".join(deps[:5]) + (" and %d more" % (len(deps) - 5) if len(deps) > 5 else "")
    if rule.id == "install":
        g["install_fix"] = INSTALL_CODES.get(g.get("code"), "Run `adb logcat` while installing for the reason.")
    evidence = []
    for m in matches:
        s = m.group(0).strip()
        s = s if len(s) <= 300 else s[:297] + "..."
        if s not in evidence:
            evidence.append(s)
    fixes = [x % g for x in rule.fixes]
    if rule.id == "duplicate_class" and not g.get("kotlin_bom"):
        fixes = fixes[1:]
    return OrderedDict([("severity", rule.sev), ("id", rule.id), ("title", rule.title % g),
                        ("explanation", rule.explain % g), ("evidence", evidence[:6]), ("fixes", fixes),
                        ("priority", rule.prio)])


def compat_findings(facts, have):
    out = []

    def add(sev, fid, title, explain, evidence, fixes, prio):
        out.append(OrderedDict([("severity", sev), ("id", fid), ("title", title), ("explanation", explain),
                                ("evidence", evidence), ("fixes", fixes), ("priority", prio)]))

    src = facts["sources"]
    agp, gradle, jdk = facts.get("agp"), facts.get("gradle"), facts.get("jdk")
    if agp and jdk and "agp_jdk" not in have:
        need = jdk_for_agp(agp)
        if need and jdk < need:
            add("error", "compat_agp_jdk", "AGP %s needs JDK %d, Gradle runs on JDK %d" % (agp, need, jdk),
                "Each AGP version has a minimum JDK: AGP 8.x needs 17, AGP 7.x needs 11.",
                ["AGP %s (%s), JDK %d (%s)" % (agp, src.get("agp"), jdk, src.get("jdk"))],
                ["Run Gradle on JDK %d: set JAVA_HOME, the IDE's Gradle JDK, or `org.gradle.java.home` in "
                 "gradle.properties." % need], 1)
    if agp and gradle and "min_gradle" not in have:
        need = min_gradle_for_agp(agp)
        if need and vtuple(gradle) < vtuple(need):
            add("error", "compat_agp_gradle", "AGP %s needs Gradle %s or later, the wrapper has %s" % (agp, need,
                                                                                                    gradle),
                "The Android Gradle plugin refuses to run on an older Gradle.",
                ["AGP %s (%s), Gradle %s (%s)" % (agp, src.get("agp"), gradle, src.get("gradle"))],
                ["In gradle/wrapper/gradle-wrapper.properties set `distributionUrl=https\\://services.gradle.org/"
                 "distributions/gradle-%s-bin.zip`." % need], 1)
    if jdk and gradle and "class_major" not in have and "flutter_java_gradle" not in have:
        need = min_gradle_for_java(jdk)
        if need and vtuple(gradle) < vtuple(need):
            add("error", "compat_jdk_gradle", "Gradle %s cannot run on JDK %d (needs Gradle %s or later)" % (
                gradle, jdk, need),
                "Gradle supports running on a JDK only from a certain version on; older Gradle fails with "
                "\"Unsupported class file major version\".",
                ["Gradle %s (%s), JDK %d (%s)" % (gradle, src.get("gradle"), jdk, src.get("jdk"))],
                ["Run Gradle on JDK 17 (works with Gradle 7.3+ and every AGP 8), or upgrade the wrapper to Gradle "
                 "%s or later (and AGP to a version that supports it)." % need], 1)
    csdk = facts.get("compileSdk")
    if agp and csdk and "compile_sdk" not in have:
        for sdk, need in SDK_MIN_AGP:
            if csdk >= sdk and vtuple(agp) < vtuple(need):
                add("warning", "compat_sdk_agp", "compileSdk %d is newer than AGP %s was tested with" % (csdk, agp),
                    "AGP prints a warning and resource or lint tasks may fail with an API level it does not know.",
                    ["compileSdk %d (%s), AGP %s" % (csdk, src.get("compileSdk"), agp)],
                    ["Upgrade AGP to %s or later." % need], 7)
                break
    if facts.get("no_namespace") and agp and vtuple(agp) >= (8,) and "namespace" not in have:
        add("error", "compat_namespace", "No namespace in %s (required by AGP %s)" % (
            ", ".join(facts["no_namespace"]), agp),
            "AGP 8 needs `namespace` in every module's android block.",
            ["android block without namespace in %s" % ", ".join(facts["no_namespace"])],
            ["Add `namespace = \"<package of the app or library>\"` to the android block (usually the same as "
             "applicationId)."], 3)
    for src_file, java_t, kt_t in facts.get("jvm_mismatch", []):
        if "jvm_target" in have:
            break
        add("warning", "compat_jvm_target", "Java target %s and Kotlin jvmTarget %s differ in %s" % (
            java_t, kt_t, src_file),
            "With Kotlin 1.8+ and Gradle 8 this fails the build with \"Inconsistent JVM-target compatibility\".",
            ["%s: targetCompatibility %s, jvmTarget %s" % (src_file, java_t, kt_t)],
            ["Use the same version in both (17 for AGP 8), or replace both with `kotlin { jvmToolchain(17) }`."], 6)
    if facts.get("jcenter") and "jcenter" not in have:
        add("warning", "compat_jcenter", "jcenter() is still listed in %s" % ", ".join(facts["jcenter"]),
            "JCenter is no longer maintained; builds that need it break or slow down.",
            ["jcenter() in %s" % ", ".join(facts["jcenter"])],
            ["Remove jcenter() and use mavenCentral(); replace libraries only published on JCenter."], 8)
    jv = facts.get("jvmargs") or ""
    m = re.search(r"-Xmx(\d+)([mMgG])", jv)
    if m and "oom" not in have:
        mb = int(m.group(1)) * (1024 if m.group(2) in "gG" else 1)
        if mb < 2048:
            add("info", "compat_heap", "Gradle daemon heap is only %s" % m.group(0),
                "Android builds with Kotlin, kapt or R8 usually need 2-4 GB.",
                ["org.gradle.jvmargs=%s (%s)" % (jv, facts["sources"].get("jvmargs"))],
                ["Set `org.gradle.jvmargs=-Xmx4g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` in "
                 "gradle.properties."], 9)
    return out


def build(facts, found, tasks, status, code_errors, files):
    findings = []
    seen = {}
    for rule, matches, name, flat in found:
        if rule.id in seen:
            seen[rule.id]["evidence"] += [e for e in (m.group(0).strip()[:300] for m in matches)
                                          if e not in seen[rule.id]["evidence"]][:3]
            continue
        f = make_finding(rule, matches, facts, flat)
        seen[rule.id] = f
        findings.append(f)
    have = set(seen)
    if "manifest_generic" in have and have & {"manifest_minsdk", "manifest_exported", "manifest_attr"}:
        findings = [f for f in findings if f["id"] != "manifest_generic"]
    if "cache" in have and have & {"class_major", "flutter_java_gradle"}:
        findings = [f for f in findings if f["id"] != "cache"]
    if "kapt" in have and "kotlin_metadata" in have:
        findings = [f for f in findings if f["id"] != "kapt"]
    findings += compat_findings(facts, have)

    if code_errors:
        real = [e for e in code_errors if "kotlin_module" not in e["file"] and ".jar!" not in e["file"]]
        if real:
            prio = 8 if any(f["priority"] <= 2 and f["severity"] == "error" for f in findings) else 4
            ev = ["%s:%d: %s" % (e["file"], e["line"], e["message"]) for e in real[:10]]
            explain = "The compiler reported errors in the source code."
            if prio == 8:
                explain += " Fix the build setup problems above first: they often cause these errors."
            findings.append(OrderedDict([("severity", "error"), ("id", "compile_errors"),
                                         ("title", "%d %s compile error%s, first in %s:%d" % (
                                             len(real), "/".join(sorted(set(e["lang"] for e in real))),
                                             "" if len(real) == 1 else "s", os.path.basename(real[0]["file"]),
                                             real[0]["line"])),
                                         ("explanation", explain), ("evidence", ev),
                                         ("fixes", ["Fix the first error first; later ones are often caused by it. "
                                                    "An `Unresolved reference` to a generated class (BuildConfig, R, "
                                                    "a Room or Hilt class) points at the build setup, not the code."]),
                                         ("priority", prio)]))
    if status == "failed" and not [f for f in findings if f["severity"] == "error"]:
        block = ""
        for n, k, t in files:
            if k == "log":
                m = re.search(r"\* What went wrong:\s*(.+?)(?:\* Try:|\* Exception is:|={5,}|BUILD FAILED|$)",
                              flatten(clean_lines(t)))
                if m:
                    block = m.group(1).strip()[:600]
                    break
        findings.append(OrderedDict([("severity", "error"), ("id", "unrecognised"),
                                     ("title", "Build failed: %s" % (block[:120] or "no message found")),
                                     ("explanation", "No known cause matched. The message from Gradle is below."),
                                     ("evidence", [block] if block else []),
                                     ("fixes", ["Run again with `--stacktrace` and read the deepest `Caused by:` "
                                                "line; it usually names the real problem.",
                                                "If the log is from an IDE sync, run the same task from the "
                                                "terminal (`./gradlew assembleDebug --stacktrace`) to get the full "
                                                "message."]), ("priority", 9)]))
    sev_rank = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (sev_rank[f["severity"]], f["priority"]))
    for f in findings:
        f.pop("priority", None)

    versions = OrderedDict()
    for k, label in (("tool", "Project"), ("agp", "AGP"), ("gradle", "Gradle"), ("jdk", "JDK"),
                     ("kotlin", "Kotlin"), ("compileSdk", "compileSdk"), ("minSdk", "minSdk"),
                     ("targetSdk", "targetSdk"), ("ndk", "NDK")):
        if facts.get(k):
            versions[label] = "%s (%s)" % (facts[k], facts["sources"][k]) if k in facts["sources"] else facts[k]
    res = OrderedDict()
    res["files"] = [OrderedDict([("file", n), ("type", k)]) for n, k, t in files]
    res["status"] = status or ("unknown" if any(k == "log" for n, k, t in files) else "not a log")
    res["failed_tasks"] = tasks
    res["versions"] = versions
    res["verdict"] = verdict(findings, status)
    res["findings"] = findings
    return res


def verdict(findings, status):
    errs = [f for f in findings if f["severity"] == "error"]
    if not errs:
        warns = [f for f in findings if f["severity"] == "warning"]
        base = "The build succeeded" if status == "successful" else "No build failure found"
        if warns:
            return base + ", but: " + "; ".join(w["title"] for w in warns[:3]) + "."
        return base + "."
    s = errs[0]["title"] + ". First fix: " + (errs[0]["fixes"][0] if errs[0]["fixes"] else "see below")
    others = [f["title"] for f in errs[1:4]]
    if others:
        s += " Also: " + "; ".join(others) + "."
    return s


def to_markdown(res):
    out = ["# Android build failure report", "", "**Verdict:** " + res["verdict"], ""]
    out.append("Read %s." % ", ".join("%s (%s)" % (os.path.basename(f["file"]) if f["file"] != "-" else "stdin",
                                                   f["type"]) for f in res["files"]))
    if res["status"] in ("failed", "successful"):
        out[-1] += " Build %s." % res["status"]
    if res["failed_tasks"]:
        out[-1] += " Failed task%s: %s." % ("" if len(res["failed_tasks"]) == 1 else "s",
                                            ", ".join("`%s`" % t for t in res["failed_tasks"][:6]))
    out.append("")
    if res["versions"]:
        out += ["| Setting | Value |", "|---|---|"]
        out += ["| %s | %s |" % (k, v) for k, v in res["versions"].items()]
        out.append("")
    for i, f in enumerate(res["findings"], 1):
        out += ["## %d. [%s] %s" % (i, f["severity"], f["title"]), "", f["explanation"], ""]
        out += ["- `%s`" % e.replace("`", "'") for e in f["evidence"]]
        if f["fixes"]:
            out += ["", "Fix:", ""] + ["- " + x for x in f["fixes"]]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain why an Android Gradle build failed.")
    ap.add_argument("files", nargs="+", help="build output (- for stdin, .gz ok) and optional project files: "
                                             "gradle-wrapper.properties, build.gradle(.kts), settings.gradle, "
                                             "gradle.properties, libs.versions.toml, `./gradlew --version` output")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    try:
        res = analyse_files(args.files)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if args.json else to_markdown(res), end="\n" if args.json else "")
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
