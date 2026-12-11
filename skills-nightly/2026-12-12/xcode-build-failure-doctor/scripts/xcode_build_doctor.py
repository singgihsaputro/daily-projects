#!/usr/bin/env python3
"""Find the real error in a failed Xcode build log and say how to fix it.

Reads xcodebuild output (raw, xcpretty or xcbeautify), fastlane gym, Flutter `flutter build ios`, React Native or
Expo `run:ios`, and CI logs such as GitHub Actions; plain or .gz, or - for stdin. It separates the error that
broke the build from the lines that only repeat it ("Command PhaseScriptExecution failed with a nonzero exit
code", "linker command failed", exit code 65), names the target, file and build step, and gives the fix for the
common causes: CocoaPods out of sync, User Script Sandboxing, node not found, Flutter config, undefined and
duplicate symbols, missing modules and libraries, simulator architecture, deployment targets and libarclite,
Swift compiler versions, signing and keychains, destinations, schemes, Swift packages, build cycles,
"Multiple commands produce", Swift 6 concurrency, compiler crashes and test failures.

Usage:
  xcode_build_doctor.py build.log [more.log ...] [--json] [--max 8]
  xcodebuild ... 2>&1 | xcode_build_doctor.py -
Exit codes: 0 no build error found, 1 the build failed (errors found), 2 not an Xcode build log.
"""
import argparse
import gzip
import json
import os
import re
import shlex
import sys
from collections import Counter, OrderedDict

ERR_MARK = "\u274c"
WARN_MARK = "\u26a0"
ARROW = "\u25b8"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
TS_RE = re.compile(r"^\ufeff?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ")
GHA_RE = re.compile(r"^##\[(error|warning|notice|debug|group|endgroup)\]")
FL_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]: ")
FL_LEVEL_RE = re.compile(r"^(?:INFO|ERROR|WARN|DEBUG) \[\d{4}-\d{2}-\d{2} [\d:.]+\]: ")
XCB_TARGET_RE = re.compile(r"^\[(?P<target>\w[\w .+-]*)\] (?=[A-Z][a-z]+ )")
TARGET_SUFFIX_RE = re.compile(r" \(in target '(?P<target>[^']+)' from project '[^']+'\)\s*$")

SRC_EXT = (r"swift|mm?|h|hh|hpp|c|cc|cpp|cxx|plist|xcconfig|storyboard|xib|xcstrings|strings|stringsdict|"
           r"entitlements|pbxproj|modulemap|metal|intentdefinition|xcdatamodel|xcassets|json|dart|jsx?|tsx?|sh|rb|"
           r"swiftinterface|xcprivacy|xcodeproj|xcworkspace")
DIAG_RE = re.compile(r"^(?P<file>(?:[^:\s][^:]*?\.(?:%s))|<unknown>)(?::(?P<line>\d+))?(?::(?P<col>\d+))?:? "
                     r"(?:(?P<kind>error|fatal error|warning|note): )?(?P<msg>\S.*)$" % SRC_EXT)
UNLOC_RE = re.compile(r"^(?:(?P<tool>[\w.+-]+): )?(?P<kind>error|fatal error|warning|note): (?P<msg>\S.*)$")
LD_RE = re.compile(r"^ld: (?!warning)(?P<msg>\S.*)$")
FLUTTER_RE = re.compile(r"^(?P<cat>[A-Z][\w -]*?) \(Xcode\): (?P<msg>\S.*)$")
ANNOT_RE = re.compile(r"^::(?P<kind>error|warning)(?: (?P<props>[^:]*))?::(?P<msg>.+)$")
LOC_ONLY_RE = re.compile(r"^(?P<file>/[^:]+):(?P<line>\d+):(?P<col>\d+)$")
STEP_RE = re.compile(r"^(?P<verb>[A-Z][A-Za-z0-9]+) (?P<detail>.*?) ?\(in target '(?P<target>[^']+)' from project "
                     r"'(?P<project>[^']+)'\)\s*$")
PRETTY_SCRIPT_RE = re.compile(r"^(?:\[(?P<target>[^\]]+)\] )?Running script '(?P<name>[^']+)'")
SCRIPT_FAIL_RE = re.compile(r"Command PhaseScriptExecution failed with a nonzero exit code")
MARKER_RE = re.compile(r"\*\* (?P<what>[A-Z][A-Z -]*?) (?P<res>SUCCEEDED|FAILED|INTERRUPTED) \*\*")
FAILED_START_RE = re.compile(r"^The following build commands failed:")
FAILED_END_RE = re.compile(r"^\(\d+ failures?\)$")
UNDEF_START_RE = re.compile(r"Undefined symbols? for architecture (?P<arch>[\w-]+):?$")
UNDEF_ONE_RE = re.compile(r"^Undefined symbol: (?P<sym>.+)$")
UNDEF_SYM_RE = re.compile(r'^"(?P<sym>.+)", referenced from:?$')
PRETTY_SYM_RE = re.compile(r"^> Symbol: (?P<sym>.+)$")
PRETTY_REF_RE = re.compile(r"^> Referenced from: (?P<ref>.+)$")
DUP_RE = re.compile(r"^(?:ld: )?duplicate symbol '?(?P<sym>[^'\s]+)'? in:?\s*(?P<rest>.*)$")
DEST_RE = re.compile(r"^\{ (?P<body>platform:.*?) ?\}$")
NOTE_TARGET_RE = re.compile(r"^(?:\d+\) |note: )?Target '[^']+'.* has .+")
CRASH_FILE_RE = re.compile(r"^\d+\.\s+.*?(?P<file>/[^\"\s:()\[\]]+\.swift)(?::(?P<line>\d+))?")
DD_PATH_RE = re.compile(r"/[^\s'\"]*?/DerivedData/[^\s'\"]+")
GYM_LOG_RE = re.compile(r"(/\S+/Library/Logs/gym/\S+\.log)")
XCODE_PATH_RE = re.compile(r"/Applications/Xcode[_-]?(?P<ver>\d+(?:\.\d+)*)?(?:[-_]?[Bb]eta)?\.app")
XCODE_VER_RE = re.compile(r"^Xcode (?P<ver>\d+(?:\.\d+)+)$")
OLD_TARGET_RE = re.compile(r"The (?:iOS|macOS|tvOS|watchOS|visionOS)(?: Simulator)? deployment target '\w+' is set to "
                           r"(?P<ver>[\d.]+), but the range of supported deployment target versions is "
                           r"(?P<min>[\d.]+) to")
XCODE_HINT_RE = re.compile(r"xcodebuild|Xcode|\.xcodeproj|\.xcworkspace|\.swift\b|\.mm?:\d+|\(in target '|Podfile|"
                           r"DerivedData|\*\* [A-Z ]+ (?:FAILED|SUCCEEDED|INTERRUPTED) \*\*|PhaseScriptExecution|"
                           r"xcrun|simctl|\.xcframework|\.framework\b|\(Xcode\)")

SECONDARY_RE = re.compile(
    r"^Command \S+ failed with a nonzero exit code|linker command failed with exit code|"
    r"symbol\(s\) not found for architecture|^(?:ld: )?\d+ duplicate symbols?\b|"
    r"exited with (?:error )?code|exit code:? \d+|Exit status: \d+|"
    r"(?i:failed to build ios (?:project|app))|Error building the application|Could not build the application|"
    r"Encountered error while (?:building|archiving)|Error launching application|"
    r"Testing cancelled because the build failed|Error packaging up the application|fastlane finished with errors|"
    r"Check out the few lines of raw|xcodebuild failed|Error archiving|^Archive [Ff]ailed|^Build [Ff]ailed\b|"
    r"failed to emit precompiled (?:header|module)|^Emitting module for \S+ failed|"
    r"^Command \S+ emitted errors but did not return a nonzero exit code")
IMPLIED = (("undefined_symbols", re.compile(r"symbol\(s\) not found|Undefined symbol")),
           ("duplicate_symbols", re.compile(r"duplicate symbols?")))

CODE_FILE_RE = re.compile(r"\.(?:swift|mm?|h|hh|hpp|c|cc|cpp|cxx|metal|dart)$")


class InputError(Exception):
    pass


def R(*parts):
    return re.compile("|".join(parts))


# id, priority (lower = more fundamental), where to look ("error" messages or "any" line), regex, title,
# explanation, fixes
RULES = [
    ("xcode_select", 1, "any", R(r"requires Xcode, but active developer directory", r'unable to find utility "xcodebuild"',
                                 r"invalid active developer path", r"^xcode-select: error"),
     "xcodebuild is pointed at the Command Line Tools, not Xcode",
     "`xcode-select` points at /Library/Developer/CommandLineTools or at an Xcode that is gone, so the build tools "
     "cannot run.",
     ["`sudo xcode-select -s /Applications/Xcode.app/Contents/Developer` (or the Xcode version you need).",
      "Check with `xcode-select -p` and `xcodebuild -version`; on CI, select the Xcode version before the build."]),
    ("license", 1, "any", R(r"agreed? to the Xcode (?:and Apple SDKs )?license", r"Xcode license agreements"),
     "The Xcode license has not been accepted",
     "A new or updated Xcode refuses to build until its license is accepted.",
     ["`sudo xcodebuild -license accept`, then `sudo xcodebuild -runFirstLaunch`."]),
    ("interrupted", 2, "any", R(r"\*\* [A-Z ]+ INTERRUPTED \*\*", r"The operation was canceled",
                                r"exceeded the maximum execution time", r"received a shutdown signal",
                                r"^Terminated: 15$", r"^Killed: 9$"),
     "The build was stopped from outside",
     "The build did not fail on its own: it was cancelled, hit the CI job's time limit, or the machine ran out of "
     "memory.",
     ["Check the CI job's timeout and whether a newer run cancelled this one.",
      "Long archives: cache the CocoaPods and Swift package downloads and DerivedData, or move tests to another job.",
      "`Killed: 9` without a timeout usually means memory: build with fewer parallel jobs (`-jobs 2`) or on a bigger "
      "runner."]),
    ("scheme_missing", 2, "error", R(r"does not contain a scheme named", r"is not currently configured for the \w+ action",
                                     r"There is no scheme named", r"[Ss]cheme .* (?:not found|does not exist)"),
     "The scheme does not exist for xcodebuild, or is not set up for this action",
     "xcodebuild only sees shared schemes (`xcshareddata/xcschemes`, committed to git); a scheme created on one Mac "
     "stays private to it.",
     ["List what xcodebuild sees: `xcodebuild -list -workspace App.xcworkspace` (or `-project`).",
      "In Xcode: Product > Scheme > Manage Schemes, tick Shared, and commit the `xcshareddata/xcschemes/*.xcscheme` "
      "file.",
      "'not configured for the test action': edit the scheme and add the test target under Test."]),
    ("project_missing", 2, "error", R(r"(?:workspace|project) (?:file )?(?:at |named )?'?[^']*'? does not exist",
                                      r"does not exist at path", r"is not a workspace file",
                                      r"does not contain an Xcode project", r"'[^']+\.xc(?:workspace|odeproj)' does not exist"),
     "The workspace or project path is wrong",
     "xcodebuild was run from a folder without the project, or with a wrong `-workspace`/`-project` path.",
     ["Run from the folder that contains it, or pass the right path (Flutter and React Native keep it in `ios/`).",
      "With CocoaPods, the `.xcworkspace` only exists after `pod install`."]),
    ("destination", 2, "error", R(r"Unable to find a (?:destination|device) matching the provided destination specifier"),
     "No simulator or device matches the -destination",
     "The `-destination` names a device or OS version that this Xcode does not have.",
     []),
    ("platform_missing", 2, "error", R(r"(?:iOS|watchOS|tvOS|visionOS|xrOS) [\d.]+ is not installed",
                                       r"No simulator runtime version from", r"[Pp]latform .* is not installed",
                                       r"runtime profile not found", r"Unable to boot the Simulator"),
     "The simulator runtime or platform is not installed",
     "Since Xcode 15 the iOS, watchOS, tvOS and visionOS platforms are separate downloads.",
     ["`xcodebuild -downloadPlatform iOS` (or Xcode > Settings > Components).",
      "`xcrun simctl list runtimes` shows what is installed; on CI pick a destination from it or use `OS=latest`."]),
    ("spm_resolution", 3, "any", R(r"Could not resolve package dependencies", r"Failed to clone repository",
                                   r"failed to resolve dependencies", r"Dependencies could not be resolved",
                                   r"package .* cannot be accessed", r"could not read Username for",
                                   r"Authentication failed for", r"Package\.resolved file is corrupted",
                                   r"out-of-date and must be regenerated", r"must be enabled before it can be used",
                                   r"[Pp]lug-?in .* (?:must be enabled|is disabled)", r"Macro .* must be enabled",
                                   r"Permission denied \(publickey\)", r"Could not read from remote repository"),
     "Swift Package dependencies could not be resolved",
     "xcodebuild resolves Swift packages before it builds anything; a private repository it cannot log in to, a "
     "version that no longer exists, a stale Package.resolved, or an untrusted plugin or macro stops the build.",
     ["Private packages: give the build machine access (an SSH key plus `-scmProvider system` to use the machine's git "
      "setup, or a `~/.netrc` entry for HTTPS).",
      "Commit `Package.resolved` (`*.xcworkspace/xcshareddata/swiftpm/`) so CI resolves the same versions; a deleted "
      "tag needs a version bump.",
      "Package plugins and macros on CI: add `-skipPackagePluginValidation -skipMacroValidation`, or trust them once "
      "in Xcode.",
      "Stale cache: delete `~/Library/Caches/org.swift.swiftpm` and DerivedData's `SourcePackages`, then "
      "`xcodebuild -resolvePackageDependencies`."]),
    ("build_db_locked", 3, "any", R(r"database is locked", r"unable to attach DB"),
     "Another build was using the same DerivedData",
     "Two builds of the same project ran at once (or Xcode was building it) and the build database was locked.",
     ["Stop the other build (`pgrep -fl xcodebuild`), or give each CI job its own `-derivedDataPath`.",
      "Xcode open on the same project also holds the lock while it indexes or builds."]),
    ("disk_full", 3, "any", R(r"No space left on device", r"not enough disk space", r"The volume is full"),
     "The disk is full",
     "The build ran out of disk space; the errors after this point are noise.",
     ["Delete `~/Library/Developer/Xcode/DerivedData`, old archives and unavailable simulators "
      "(`xcrun simctl delete unavailable`).",
      "On hosted CI runners, remove Xcode versions and SDKs you do not use before the build."]),
    ("compiler_crash", 3, "any", R(r"failed due to signal", r"^Stack dump:$", r"Segmentation fault: 11",
                                   r"Illegal instruction: 4", r"swift-frontend.*(?:crash|terminated)",
                                   r"^Please submit a bug report"),
     "The Swift compiler crashed",
     "The compiler itself failed, so there is no normal error message. The file it was working on is in the stack "
     "dump; `Killed: 9` means the system killed it, usually for lack of memory.",
     ["Simplify the code at the file and line named above: add explicit types to long expressions, closures and literals, "
      "and split very large functions.",
      "Delete DerivedData and build again; then try the latest Xcode, where many compiler crashes are fixed.",
      "`Killed: 9` on CI: fewer parallel jobs (`-jobs 2`) or a bigger runner."]),
    ("pods_out_of_sync", 4, "any", R(r"The sandbox is not in sync with the Podfile\.lock"),
     "CocoaPods: the Pods folder is not in sync with Podfile.lock",
     "The `[CP] Check Pods Manifest.lock` script found that `Pods/Manifest.lock` does not match `Podfile.lock`: "
     "`pod install` was not run after the Podfile changed, or not at all on this machine.",
     ["Run `pod install` in the folder with the Podfile (`ios/` for Flutter and React Native), then build again.",
      "On CI, run `pod install` before the build (cache `Pods/` keyed on `Podfile.lock`) and commit `Podfile.lock`.",
      "If it keeps happening, use the CocoaPods version named at the end of `Podfile.lock` (`COCOAPODS:`)."]),
    ("sandbox", 4, "any", R(r"Sandbox: [\w.+-]+\(\d+\) deny\(\d+\)"),
     "User Script Sandboxing blocked a build script",
     "Since Xcode 15, Run Script phases run sandboxed (`ENABLE_USER_SCRIPT_SANDBOXING`): a script that reads or "
     "writes a file not listed in its Input or Output Files is denied. CocoaPods' `[CP]` scripts (rsync), Flutter "
     "and React Native scripts hit this.",
     ["Set `User Script Sandboxing` (`ENABLE_USER_SCRIPT_SANDBOXING`) to `No` in the target's Build Settings.",
      "Or, for your own scripts, list every file they read and write in the phase's Input Files and Output Files."]),
    ("node_missing", 4, "any", R(r"node: (?:command )?not found", r"Can't find 'node' binary",
                                 r"env: node: No such file or directory",
                                 r"NODE_BINARY.*(?:not found|No such file|is not set|empty)"),
     "React Native: the build script cannot find node",
     "Xcode runs build scripts with a minimal PATH, so a `node` installed with nvm, fnm, asdf or Homebrew is not "
     "found by the 'Bundle React Native code and images' script.",
     ["Create `ios/.xcode.env.local` with `export NODE_BINARY=$(command -v node)` (run it in the shell where `node` "
      "works); keep that file out of git.",
      "Or set `NODE_BINARY` to the full path in `ios/.xcode.env`, which is committed and shared.",
      "Then build again (Expo: `npx expo run:ios`)."]),
    ("flutter_config", 4, "any", R(r"Generated\.xcconfig", r"flutter_export_environment", r"FLUTTER_ROOT",
                                   r"'Flutter/Flutter\.h' file not found", r"xcode_backend\.sh: (?:No such file|line \d+)"),
     "Flutter: the generated iOS configuration is missing",
     "`ios/Flutter/Generated.xcconfig` and `flutter_export_environment.sh` are written by `flutter pub get` and are "
     "not committed; building in Xcode or with xcodebuild before it ran, or after `flutter clean`, fails.",
     ["Run `flutter pub get`, then `cd ios && pod install`, then build again (or `flutter build ios --config-only` "
      "before opening Xcode).",
      "On CI, run `flutter pub get` before xcodebuild or fastlane.",
      "If `FLUTTER_ROOT` points at an old path, the Flutter SDK moved: `flutter pub get` rewrites it."]),
    ("crashlytics", 5, "any", R(r"GOOGLE_APP_ID", r"Could not (?:get|find) GoogleService", r"upload-symbols",
                                r"FirebaseCrashlytics/run", r"Crashlytics.*(?:error|failed)"),
     "Firebase Crashlytics' build script failed",
     "The Crashlytics Run Script needs GoogleService-Info.plist inside the built app and the dSYM as its inputs.",
     ["Add GoogleService-Info.plist to the app target (Target Membership) so it is copied into the bundle; "
      "per-environment copies must be put in place by a script that runs before the Crashlytics phase.",
      "Make the Crashlytics Run Script the last build phase and list "
      "`${DWARF_DSYM_FOLDER_PATH}/${DWARF_DSYM_FILE_NAME}` and `$(BUILT_PRODUCTS_DIR)/$(INFOPLIST_PATH)` as its Input "
      "Files.",
      "Set Debug Information Format to `DWARF with dSYM File` for the configuration you archive."]),
    ("build_input_missing", 5, "any", R(r"Build input files? cannot be found", r"lstat\(.+\): No such file or directory",
                                        r"The file .* couldn.t be opened because there is no such file",
                                        r"no such file or directory: '[^']+'"),
     "A file the project references is missing on disk",
     "The project lists a file that is not there: git-ignored or never committed, generated by a step that did not "
     "run, or moved outside Xcode.",
     ["Check that it is committed (`git ls-files | grep <name>`); generated or secret files (GoogleService-Info.plist, "
      ".env, xcconfig) must be created by a CI step before the build.",
      "If it was moved or deleted, fix or remove the red file reference in the Project navigator.",
      "If a Run Script creates it, list it in that phase's Output Files so later steps wait for it."]),
    ("info_plist", 5, "error", R(r"does not have an Info\.plist", r"Info\.plist.*(?:couldn.t be|could not be|"
                                 r"unexpected character|parse error|is not a valid|[Ff]ailed to parse|cannot be read)"),
     "Info.plist is missing or invalid",
     "The target's `INFOPLIST_FILE` points at a missing file, or the file does not parse.",
     ["Check `INFOPLIST_FILE` for every configuration (the path is relative to the project folder).",
      "Validate it: `plutil -lint path/to/Info.plist` (a leftover merge conflict marker breaks it).",
      "Do not add Info.plist to Copy Bundle Resources."]),
    ("multiple_commands", 5, "error", R(r"Multiple commands produce"),
     "Two build steps write the same file",
     "The new build system refuses to let two tasks produce the same output file.",
     []),
    ("build_cycle", 5, "error", R(r"^Cycle (?:inside|in dependencies)", r"Cycle detected", r"[Cc]ycle in dependencies"),
     "Build cycle between build phases or targets",
     "Tasks depend on each other. Usually a Run Script phase without declared outputs sits after 'Embed Foundation "
     "Extensions' or 'Thin Binary', or two targets depend on each other.",
     ["In the app target's Build Phases, drag 'Embed Foundation Extensions' (or 'Embed App Extensions') above the "
      "Run Script phases (Flutter: above 'Thin Binary').",
      "Give Run Script phases explicit Input and Output Files.",
      "For a cycle between targets, remove the dependency or framework link that goes the wrong way."]),
    ("signing_keychain", 6, "any", R(r"errSecInternalComponent", r"User interaction is not allowed",
                                     r"unable to build chain to self-signed root",
                                     r"The specified item could not be found in the keychain"),
     "codesign could not use the signing key (keychain)",
     "codesign found the certificate but could not use its private key: the keychain is locked, or its key "
     "partition list does not allow codesign. Typical on CI and over SSH.",
     ["Before the build: `security unlock-keychain -p \"$KEYCHAIN_PASSWORD\" build.keychain`.",
      "Let codesign use the key: `security set-key-partition-list -S apple-tool:,apple: -s -k "
      "\"$KEYCHAIN_PASSWORD\" build.keychain`.",
      "Make the keychain searchable: `security list-keychains -d user -s build.keychain login.keychain` "
      "(fastlane: `setup_ci` and `match` do this).",
      "`unable to build chain to self-signed root`: install the current Apple WWDR intermediate certificate."]),
    ("signing", 6, "error", R(r"No profiles? for '[^']+' (?:were|was) found", r"[Pp]rovisioning profile .*(?:doesn't include|"
                              r"doesn't match|has expired|not found|doesn't support|is not)",
                              r"No signing certificate", r"requires a development team", r"requires a provisioning profile",
                              r"No Account for Team", r"Signing certificate .* (?:is invalid|has expired|not found)",
                              r"There are no accounts registered", r"doesn't match the entitlements file",
                              r"Failed Registering Bundle Identifier", r"has no devices from which to generate",
                              r"[Cc]ode [Ss]igning is required"),
     "Code signing settings do not match a certificate or profile",
     "The archive or device build needs a certificate and a provisioning profile that match the bundle ID, team "
     "and capabilities.",
     ["Read the message below: missing team (set `DEVELOPMENT_TEAM`), no profile for the bundle ID, a profile "
      "without this certificate, or a capability the profile lacks.",
      "Automatic signing on CI: pass `-allowProvisioningUpdates` with an App Store Connect API key "
      "(`-authenticationKeyPath`, `-authenticationKeyID`, `-authenticationKeyIssuerID`).",
      "Manual signing: import the .p12 into the build keychain, install the profile, and set "
      "`PROVISIONING_PROFILE_SPECIFIER` and `CODE_SIGN_IDENTITY` for the archive configuration.",
      "Capability or entitlement mismatch: enable it for the App ID in the developer portal, then regenerate the "
      "profile."]),
    ("codesign_detritus", 6, "any", R(r"resource fork, Finder information, or similar detritus not allowed"),
     "codesign refused files with extended attributes",
     "Some file in the app bundle carries Finder or quarantine attributes that codesign does not accept.",
     ["Remove them: `xattr -cr .` in the project folder, then delete DerivedData and build again.",
      "Projects inside iCloud Drive or Dropbox folders keep getting them: move the project out."]),
    ("swift_version_module", 6, "error", R(r"[Mm]odule compiled with Swift [\d.]+ cannot be imported by the Swift [\d.]+ "
                                           r"compiler", r"compiled module was created by (?:a newer|an older) version",
                                           r"failed to build module '[^']+' (?:from its module interface|for importation)"),
     "A prebuilt framework was built with a different Swift compiler",
     "Binary frameworks without a module interface (.swiftinterface) only work with the exact compiler that built "
     "them, so a new Xcode breaks them.",
     ["Update the dependency to a release built for this Xcode, ideally an XCFramework built with "
      "`BUILD_LIBRARY_FOR_DISTRIBUTION = YES`.",
      "Carthage: `carthage update --use-xcframeworks`; vendored frameworks: rebuild them from source with this Xcode.",
      "Or build with the Xcode version the framework was made for until it is updated."]),
    ("deployment_target", 6, "error", R(r"has a minimum deployment target of", r"libarclite",
                                        r"Compiling for (?:iOS|macOS|tvOS|watchOS|visionOS) [\d.]+, but module"),
     "Deployment target too low for a dependency or for this Xcode",
     "Either a module needs a newer OS than the target builds for, or (`libarclite`) pods with a very old deployment "
     "target need a library that Xcode 14.3 and later no longer ship.",
     ["A module needs a newer OS: raise the app's `IPHONEOS_DEPLOYMENT_TARGET` (and `platform :ios` in the Podfile) "
      "to at least what it needs, or use an older version of that dependency.",
      "`libarclite` not found: add a Podfile `post_install` hook that sets `IPHONEOS_DEPLOYMENT_TARGET` to 12.0 or "
      "higher for every pod target, then `pod install` (see references/xcode-builds.md)."]),
    ("arch_mismatch", 6, "any", R(r"building for '?(?:iOS[- ]?[Ss]imulator|iOS)'?, but linking in (?:object file|dylib|"
                                  r"library)", r"Could not find module '[^']+' for target '[^']+'; found:",
                                  r"but attempting to link with file built for", r"missing required architecture",
                                  r"built for (?:iOS|iOS-simulator|macOS)\b.*but (?:linking|the target)"),
     "A library has no slice for the architecture or platform being built",
     "The linker got a binary built for devices while building for the simulator (or the reverse), or an x86_64-only "
     "binary in an Apple Silicon simulator build.",
     ["Use an XCFramework version of the library (it carries device and simulator slices); inspect a binary with "
      "`lipo -info` or `xcrun vtool -show-build`.",
      "Remove leftover `EXCLUDED_ARCHS[sdk=iphonesimulator*] = arm64` and `VALID_ARCHS` from the target, the Podfile "
      "`post_install` hook and xcconfig files.",
      "Xcode under Rosetta or an `arch -x86_64` shell builds x86_64: check `uname -m` where the build runs."]),
    ("bitcode", 7, "any", R(r"does not contain bitcode", r"bitcode bundle could not be generated",
                            r"built without full bitcode"),
     "Bitcode settings from an old project",
     "Xcode 14 and later no longer build or accept bitcode.",
     ["Set `ENABLE_BITCODE = NO` for the app, its extensions and every pod (Podfile `post_install`).",
      "Update binary dependencies that were built with bitcode."]),
    ("app_icon", 7, "any", R(r"None of the input catalogs contained a matching (?:stickers icon set or )?app icon set",
                             r"app icon set .* has an unassigned child", r"[Mm]issing required icon",
                             r"did not have any applicable content"),
     "The app icon set is missing or incomplete",
     "The asset catalog compiler could not find or use the icon set named in the build settings.",
     ["Make `ASSETCATALOG_COMPILER_APPICON_NAME` (Primary App Icon Set Name) match the icon set's name in the asset "
      "catalog, for every configuration.",
      "Xcode 14+: one 1024x1024 PNG without transparency is enough; remove unassigned or wrongly sized images.",
      "Check that the asset catalog is a member of the app target."]),
    ("no_such_module", 7, "error", R(r"[Nn]o such module '[^']+'", r"[Mm]odule '[^']+' not found", r"'[^']+' file not found",
                                     r"Unable to find module dependency: '[^']+'",
                                     r"[Cc]ould not build (?:Objective-C )?module '[^']+'"),
     "A module or header was not found",
     "The compiler cannot see a dependency: the project was built instead of the workspace, `pod install` or "
     "package resolution did not run, the dependency is not linked to this target, or not for this configuration.",
     []),
    ("library_not_found", 7, "error", R(r"library not found for -l", r"library '[^']+' not found", r"framework not found",
                                        r"framework '[^']+' not found", r"^ld: file not found: (?!.*libarclite)"),
     "The linker could not find a library or framework",
     "A library or framework is listed for linking but is not where the search paths say.",
     []),
    ("undefined_symbols", 8, "error", R(r"^Undefined symbols? "),
     "Undefined symbols when linking",
     "The code calls something that none of the linked libraries provides.",
     ["Find which library defines it: `nm -gU path/to/libFoo.a | grep <symbol>`, or search the pod or package that "
      "provides the class.",
      "Link that library or framework to the target that references it (Build Phases > Link Binary With Libraries; "
      "CocoaPods: list the pod under that target in the Podfile and run `pod install`).",
      "If the referencing file belongs to a target that should not use it, remove it from that target (Target "
      "Membership)."]),
    ("duplicate_symbols", 8, "error", R(r"^duplicate symbol"),
     "Duplicate symbols when linking",
     "The same code is linked twice: a library added through both CocoaPods and Swift Package Manager, a static "
     "library inside two frameworks, or a source file compiled twice.",
     ["Check Link Binary With Libraries, Embedded frameworks and Other Linker Flags of the target and remove one "
      "copy.",
      "`-all_load` pulls in every object of every static library; prefer `-ObjC`, or `-force_load` for the one "
      "library that needs it.",
      "A file listed twice in Compile Sources: remove the duplicate entry."]),
    ("swift_concurrency", 9, "error", R(r"risks causing data races", r"actor-isolated", r"is not concurrency-safe",
                                        r"non-[Ss]endable type", r"does not conform to the 'Sendable' protocol",
                                        r"nonisolated context", r"@Sendable closure", r"global actor '[^']+'-isolated"),
     "Swift 6 concurrency checking errors",
     "Swift 6 language mode (or `SWIFT_STRICT_CONCURRENCY = complete`) checks at build time that data is not shared "
     "across threads unsafely.",
     ["UI code: mark the type or function `@MainActor`, and call main-actor code from async code with `await`.",
      "Values passed between tasks must be `Sendable`: make structs and enums Sendable; put shared mutable state in "
      "an actor.",
      "Global and static `var`s: make them `let`, isolate them (`@MainActor static var`), or as a last resort "
      "`nonisolated(unsafe)`.",
      "To ship now: keep `SWIFT_VERSION = 5` with `SWIFT_STRICT_CONCURRENCY = targeted` and migrate module by "
      "module; a package with `swift-tools-version: 6.0` can set `swiftLanguageModes: [.v5]`."]),
    ("availability", 9, "error", R(r"is only available in (?:iOS|macOS|watchOS|tvOS|visionOS|Mac Catalyst|application "
                                   r"extensions)[ \w]* [\d.]+ or newer", r"is unavailable in (?:iOS|macOS|watchOS|tvOS|"
                                   r"application extensions)", r"has been explicitly marked unavailable"),
     "An API is newer than the deployment target",
     "The code calls an API that does not exist on the oldest OS version the target supports.",
     ["Wrap the call in `if #available(iOS 17, *) { ... } else { ... }` (with the version from the message) or mark "
      "the function `@available`.",
      "Or raise the deployment target if you no longer support the older versions."]),
    ("swiftlint", 9, "error", R(r"Violation: .*\([a-z_]+\)\s*$"),
     "SwiftLint reported errors",
     "SwiftLint's Run Script phase fails the build when a rule at error severity is violated.",
     ["Fix the lines below, or tune the rule in `.swiftlint.yml` (severity, `excluded` paths).",
      "Warnings only fail the build with `--strict`."]),
    ("test_failures", 10, "error", R(r"^-\[[\w.]+ \w+\] : ", r"XCT(?:Assert\w*|Fail|Unwrap)\b.* failed"),
     "Unit tests failed",
     "The build succeeded and the tests ran; these assertions failed.",
     ["Run one test locally with the same destination: `xcodebuild test -scheme <Scheme> -destination '<same as "
      "CI>' -only-testing:<Target>/<Class>/<test>`.",
      "Tests that pass locally but fail on CI often depend on time zone, locale, the date or simulator state: set "
      "them in the test."]),
]
RULE = OrderedDict((r[0], r) for r in RULES)
EXTRA = {
    "compile": (11, "Compile errors", "The compiler stopped on errors in the source code."),
    "script_failed": (5, "A Run Script build phase failed", "A Run Script phase exited with an error."),
    "other": (12, "Other errors", "Errors the script has no specific advice for; read them in order."),
    "no_error_found": (13, "The build failed, but this log does not show why",
                       "Only the summary of the failure is here: the formatter (xcpretty, fastlane) or the CI step "
                       "hid the lines that explain it."),
    "old_deployment_target": (20, "Targets with a deployment target below what this Xcode supports",
                              "Xcode warns and may fail on libarclite or missing APIs for these targets."),
}

COMPILE_HINTS = [
    (re.compile(r"cannot find (?:type )?'[^']+' in scope|use of undeclared identifier|unknown type name"),
     "`cannot find ... in scope`: a missing `import`, a file that is not a member of this target (Target Membership), "
     "or code behind an `#if` that is off in this configuration."),
    (re.compile(r"has no member|no member named|[Ee]xtra argument|[Mm]issing argument|[Ii]ncorrect argument label|"
                r"cannot convert value of type|has no exported member"),
     "Calls that no longer match an API: if this code did not change, a dependency was updated; compare "
     "`Podfile.lock` or `Package.resolved` with the last good build."),
    (re.compile(r"unable to type-check this expression in reasonable time"),
     "`unable to type-check this expression in reasonable time`: split the expression and add explicit types."),
    (re.compile(r"\[-Werror|treated as (?:an )?error|is deprecated"),
     "A warning is treated as an error (`SWIFT_TREAT_WARNINGS_AS_ERRORS`, `GCC_TREAT_WARNINGS_AS_ERRORS` or "
     "`-Werror`): fix it or turn that off for this configuration."),
]


def open_text(path):
    if path == "-":
        data = sys.stdin.buffer.read()
    else:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except (IOError, OSError) as e:
            raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    return data.decode("utf-8", errors="replace")


def normalize(line):
    s = ANSI_RE.sub("", line).rstrip("\r\n")
    tools = set()
    mark = None
    m = TS_RE.match(s)
    if m:
        s = s[m.end():]
        tools.add("GitHub Actions")
    m = GHA_RE.match(s)
    if m:
        s = s[m.end():]
        tools.add("GitHub Actions")
        if m.group(1) in ("error", "warning"):
            mark = m.group(1)
    m = FL_RE.match(s) or FL_LEVEL_RE.match(s)
    if m:
        s = s[m.end():]
        tools.add("fastlane")
    t = s.strip()
    if t.startswith(ARROW):
        t = t[1:].strip()
        tools.add("xcpretty/xcbeautify")
    if t.startswith(ERR_MARK):
        t = t[1:].strip()
        mark = "error"
        tools.add("xcpretty/xcbeautify")
    elif t.startswith(WARN_MARK):
        t = t[1:].lstrip("\ufe0f").strip()
        mark = "warning"
        tools.add("xcpretty/xcbeautify")
    return s, t, mark, tools


def script_name(detail):
    m = re.match(r"((?:\\ |\S)+)(?: /.*)?$", detail)
    return (m.group(1) if m else detail).replace("\\ ", " ")


def short_detail(verb, detail):
    if verb == "PhaseScriptExecution":
        return script_name(detail)
    paths = re.findall(r"(?:\\ |[^\s])+", detail)
    for p in reversed(paths):
        p = p.replace("\\ ", " ")
        if "/" in p:
            return os.path.basename(p)
    return detail.replace("\\ ", " ")[:80]


def demangle_hint(sym):
    s = sym.lstrip("_")
    m = re.match(r"OBJC_(?:CLASS|METACLASS)_\$_(\w+)", s)
    if m:
        return "objc", m.group(1)
    m = re.match(r"\$s(\d+)(\w+)", s)
    if m:
        n = int(m.group(1))
        return "swift", m.group(2)[:n]
    if "swift_FORCE_LOAD" in s or s.startswith("swift_"):
        return "swift_runtime", s
    if s.startswith("_Z") or "std::" in sym or "operator new" in sym:
        return "cpp", sym
    if s == "main":
        return "main", sym
    return "c", s


class Parser(object):
    def __init__(self):
        self.issues = []
        self.warnings = Counter()
        self.secondary = OrderedDict()
        self.failed_cmds = []
        self.markers = []
        self.steps = []
        self.undef = OrderedDict()
        self.undef_arch = []
        self.dups = OrderedDict()
        self.dest = {"requested": [], "available": [], "ineligible": []}
        self.script_failures = []
        self.crash_files = []
        self.old_targets = OrderedDict()
        self.tools = set()
        self.cmd = None
        self.xcode = None
        self.gym_log = None
        self.lines = 0
        self.hint_lines = 0
        self.files = []

    def add_secondary(self, msg, loc):
        if re.search(r"(?i)failed to build ios project|react-native|expo", msg):
            self.tools.add("React Native/Expo")
        key = re.sub(r"\s+", " ", msg.strip())[:200]
        if key not in self.secondary:
            self.secondary[key] = [0, loc]
        self.secondary[key][0] += 1

    def add_issue(self, kind, msg, loc, step, file=None, line=None, col=None):
        target = step["target"] if step else None
        m = TARGET_SUFFIX_RE.search(msg)
        if m:
            target = m.group("target")
            msg = msg[:m.start()]
        it = {"kind": kind, "msg": msg.strip(), "file": file, "line": line, "col": col, "target": target,
              "step": step["n"] if step else None, "loc": loc, "notes": []}
        self.issues.append(it)
        return it

    def parse_cmd(self, t):
        i = t.find("xcodebuild")
        cmdline = t[i:].split(" | ")[0]
        args = None
        for cand in (cmdline, re.sub(r"[\"')]+$", "", cmdline)):
            try:
                args = shlex.split(cand)
                break
            except ValueError:
                continue
        if args is None:
            args = cmdline.split()
        if len(args) < 2 or (self.cmd and self.cmd["action"]):
            return
        c = {"action": [], "raw": cmdline[:400]}
        flags = ("-workspace", "-project", "-scheme", "-configuration", "-destination", "-sdk", "-archivePath",
                 "-derivedDataPath", "-exportOptionsPlist")
        k = 1
        while k < len(args):
            a = args[k]
            if a in flags and k + 1 < len(args):
                c[a.lstrip("-")] = args[k + 1]
                k += 2
                continue
            if a in ("build", "archive", "test", "build-for-testing", "test-without-building", "clean", "analyze",
                     "-exportArchive", "-resolvePackageDependencies"):
                c["action"].append(a.lstrip("-"))
            k += 1
        if c["action"] or self.cmd is None:
            self.cmd = c

    def feed(self, text, name):
        self.files.append(name)
        state = None
        dest_section = None
        cur_step = None
        cur_sym = None
        cur_dup = None
        last_issue = None
        next_is_cmd = False
        found = 0
        for i, line in enumerate(text.splitlines(), 1):
            raw, t, mark, tools = normalize(line)
            self.lines += 1
            if not t:
                if state in ("undef", "dup"):
                    state = None
                continue
            self.tools |= tools
            if XCODE_HINT_RE.search(t):
                self.hint_lines += 1
            indented = raw[:1] in (" ", "\t") or t.startswith("> ")
            loc = (name, i)

            if self.xcode is None:
                m = XCODE_PATH_RE.search(t) or XCODE_VER_RE.match(t)
                if m and m.group("ver"):
                    self.xcode = m.group("ver")
            m = GYM_LOG_RE.search(t)
            if m:
                self.gym_log = m.group(1)
            if next_is_cmd:
                next_is_cmd = False
                if "xcodebuild" in t and (self.cmd is None or not self.cmd["action"]):
                    self.parse_cmd(t)
                    continue
            if t == "Command line invocation:":
                next_is_cmd = True
                continue
            if (self.cmd is None or not self.cmd["action"]) and re.search(r"(?:^|[\s/$\"'(])xcodebuild\s+-", t) \
                    and "error" not in t:
                self.parse_cmd(t)

            if state == "failed":
                if FAILED_END_RE.match(t):
                    state = None
                    continue
                m = STEP_RE.match(t)
                if m:
                    self.failed_cmds.append({"step": m.group("verb"),
                                             "what": short_detail(m.group("verb"), m.group("detail")),
                                             "target": m.group("target")})
                elif not re.match(r"^(?:Archiving|Building|Testing|Cleaning|Analyzing) ", t):
                    self.failed_cmds.append({"step": t.split(" ")[0], "what": " ".join(t.split(" ")[1:])[:80],
                                             "target": ""})
                continue
            if state == "undef":
                m = UNDEF_SYM_RE.match(t) or PRETTY_SYM_RE.match(t)
                if m:
                    cur_sym = m.group("sym").strip('"')
                    self.undef.setdefault(cur_sym, [])
                    continue
                m = PRETTY_REF_RE.match(t)
                if (m or indented) and cur_sym:
                    ref = m.group("ref") if m else t
                    ref = re.sub(r"^(?:objc-class-ref|objc-cat-cls|type metadata accessor for .*?|\S+) in ", "", ref)
                    self.undef[cur_sym].append(ref.strip())
                    continue
                state = None
            if state == "dup":
                if indented:
                    self.dups[cur_dup].append(t.lstrip("> ").strip())
                    continue
                state = None

            m = DEST_RE.match(t)
            if m and dest_section:
                d = OrderedDict()
                for part in re.split(r", (?=\w+:)", m.group("body")):
                    if ":" in part:
                        k, v = part.split(":", 1)
                        d[k.strip()] = v.strip()
                self.dest[dest_section].append(d)
                continue
            if re.match(r"^Available destinations for", t):
                dest_section = "available"
                continue
            if re.match(r"^Ineligible destinations for", t):
                dest_section = "ineligible"
                continue
            dest_section = None

            m = MARKER_RE.search(t)
            if m:
                self.markers.append(m.group(0))
                if m.group("res") == "FAILED":
                    self.add_secondary(m.group(0), loc)
                elif m.group("res") == "INTERRUPTED":
                    last_issue = self.add_issue("error", m.group(0), loc, None)
                cur_step = None
                continue
            if FAILED_START_RE.match(t):
                state = "failed"
                cur_step = None
                continue
            m = UNDEF_START_RE.search(t)
            if m:
                state = "undef"
                cur_sym = None
                self.undef_arch.append(m.group("arch"))
                last_issue = self.add_issue("error", t, loc, cur_step)
                continue
            m = UNDEF_ONE_RE.match(t) or (FLUTTER_RE.match(t) and UNDEF_ONE_RE.match(FLUTTER_RE.match(t).group("msg")))
            if m:
                self.undef.setdefault(m.group("sym").strip(), [])
                last_issue = self.add_issue("error", "Undefined symbol: " + m.group("sym").strip(), loc, cur_step)
                continue
            m = DUP_RE.match(t)
            if m:
                state = "dup"
                cur_dup = m.group("sym")
                self.dups.setdefault(cur_dup, [])
                if m.group("rest"):
                    self.dups[cur_dup].extend(x.strip() for x in m.group("rest").split(" and "))
                last_issue = self.add_issue("error", "duplicate symbol " + cur_dup, loc, cur_step)
                continue

            m = STEP_RE.match(t) if raw[:1] not in (" ", "\t") else None
            if m:
                cur_step = {"n": len(self.steps), "verb": m.group("verb"), "detail": m.group("detail"),
                            "target": m.group("target"), "out": [], "loc": loc}
                self.steps.append(cur_step)
                if "xcpretty/xcbeautify" not in tools:
                    self.tools.add("raw xcodebuild")
                continue
            m = PRETTY_SCRIPT_RE.match(t)
            if m:
                cur_step = {"n": len(self.steps), "verb": "PhaseScriptExecution", "detail": m.group("name"),
                            "target": m.group("target"), "out": [], "loc": loc}
                self.steps.append(cur_step)
                continue
            m = XCB_TARGET_RE.match(t)
            if m and not t.startswith("[CP]"):
                cur_step = {"n": len(self.steps), "verb": "Step", "detail": t[m.end():], "target": m.group("target"),
                            "out": [], "loc": loc}
                self.steps.append(cur_step)
                continue

            if SCRIPT_FAIL_RE.search(t):
                step = cur_step if cur_step and cur_step["verb"] == "PhaseScriptExecution" else None
                if step is None:
                    for s in reversed(self.steps):
                        if s["verb"] == "PhaseScriptExecution":
                            step = s
                            break
                self.script_failures.append({"step": step, "loc": loc})
                self.add_secondary(t, loc)
                continue

            # diagnostics
            kind = msg = file = ln = col = None
            fm = FLUTTER_RE.match(t)
            am = ANNOT_RE.match(t)
            if am:
                self.tools.add("GitHub Actions")
                kind, msg = am.group("kind"), am.group("msg")
                props = dict(x.split("=", 1) for x in (am.group("props") or "").split(",") if "=" in x)
                file, ln, col = props.get("file"), props.get("line"), props.get("col")
            elif fm:
                self.tools.add("Flutter")
                kind = "warning" if fm.group("cat").lower().startswith("warning") else "error"
                msg = fm.group("msg")
            else:
                dm = DIAG_RE.match(t)
                if dm and (dm.group("kind") or (mark and dm.group("line"))):
                    kind = dm.group("kind") or mark
                    msg = dm.group("msg")
                    if dm.group("file") != "<unknown>":
                        file, ln, col = dm.group("file"), dm.group("line"), dm.group("col")
                else:
                    um = UNLOC_RE.match(t)
                    if um:
                        kind = um.group("kind")
                        msg = um.group("msg")
                        if um.group("tool") in ("ld", "clang", "xcodebuild", "codesign", "actool", "ibtool"):
                            msg = um.group("tool") + ": " + msg
                    else:
                        lm = LD_RE.match(t)
                        if lm:
                            kind, msg = "error", t
                        elif mark:
                            kind, msg = mark, t
            if kind == "fatal error":
                kind = "error"
            if kind:
                if kind == "note":
                    if last_issue is not None and len(last_issue["notes"]) < 6:
                        last_issue["notes"].append(msg)
                    continue
                if SECONDARY_RE.search(msg):
                    self.add_secondary(msg, loc)
                    continue
                if kind == "warning":
                    self.warnings[msg[:200]] += 1
                    om = OLD_TARGET_RE.search(msg)
                    if om:
                        tm = TARGET_SUFFIX_RE.search(msg)
                        tgt = tm.group("target") if tm else (cur_step["target"] if cur_step else None)
                        if tgt:
                            self.old_targets[tgt] = (om.group("ver"), om.group("min"))
                    continue
                last_issue = self.add_issue("error", msg, loc, cur_step, file, ln, col)
                if "Unable to find a destination matching" in msg or "Unable to find a device matching" in msg:
                    dest_section = "requested"
                found += 1
                continue

            lm = LOC_ONLY_RE.match(t)
            if lm and last_issue is not None and last_issue["file"] is None and last_issue["loc"][1] >= i - 2:
                last_issue["file"], last_issue["line"], last_issue["col"] = lm.group("file"), lm.group("line"), \
                    lm.group("col")
                continue
            if NOTE_TARGET_RE.match(t) and last_issue is not None and len(last_issue["notes"]) < 6:
                last_issue["notes"].append(re.sub(r"^(?:\d+\) |note: )", "", t))
                continue
            cm = CRASH_FILE_RE.match(t)
            if cm:
                known = [x for x in self.crash_files if x[0] == cm.group("file")]
                if not known:
                    self.crash_files.append([cm.group("file"), cm.group("line")])
                elif not known[0][1] and cm.group("line"):
                    known[0][1] = cm.group("line")
            if SECONDARY_RE.search(t):
                self.add_secondary(t, loc)
                continue
            matched = False
            for rid, prio, scope, rx, title, explain, fixes in RULES:
                if scope == "any" and rx.search(t):
                    last_issue = self.add_issue("error", t, loc, cur_step)
                    matched = True
                    break
            if matched:
                continue
            if cur_step is not None and cur_step["verb"] == "PhaseScriptExecution":
                if not re.match(r"^(?:cd |export |/bin/sh -c |builtin-|PATH=)", t):
                    cur_step["out"].append(t[:300])
                    if len(cur_step["out"]) > 40:
                        del cur_step["out"][0]
        return found


def classify(it):
    for rid, prio, scope, rx, title, explain, fixes in RULES:
        if rx.search(it["msg"]):
            return rid
    if it["file"] and CODE_FILE_RE.search(it["file"]):
        return "compile"
    return "other"


def where(it, multi):
    parts = []
    if it.get("target"):
        parts.append("target " + it["target"])
    name, n = it["loc"]
    parts.append(("%s line %d" % (os.path.basename(name), n)) if multi else ("log line %d" % n))
    return ", ".join(parts)


def src(it):
    if not it["file"]:
        return ""
    s = os.path.basename(it["file"])
    if it["line"]:
        s += ":" + it["line"]
        if it["col"]:
            s += ":" + it["col"]
    return "`%s` " % s


def short_path(m):
    parts = m.group(0).rstrip(".,:;)").split("/")
    app = [i for i, x in enumerate(parts) if re.search(r"\.(?:app|appex|framework|xcarchive)$", x)]
    keep = parts[app[0]:] if app else parts[-2:]
    return "DerivedData/.../" + "/".join(keep) + m.group(0)[len(m.group(0).rstrip(".,:;)")):]


def clip(s, n=300):
    s = DD_PATH_RE.sub(short_path, re.sub(r"\s+", " ", s).strip())
    return s if len(s) <= n else s[:n - 3] + "..."


def unique(items, key):
    seen = OrderedDict()
    for it in items:
        k = key(it)
        if k not in seen:
            seen[k] = [it, 0]
        seen[k][1] += 1
    return list(seen.values())


def build(p, max_lines):
    multi = len(p.files) > 1
    groups = OrderedDict()
    seen = set()
    issues = []
    for it in p.issues:
        key = (it["msg"].lower(), os.path.basename(it["file"] or ""), it["line"], it["col"])
        if key in seen:
            continue
        seen.add(key)
        issues.append(it)
    for it in issues:
        it["code"] = classify(it)
        groups.setdefault(it["code"], []).append(it)
    for code, rx in IMPLIED:
        if code not in groups and any(rx.search(k) for k in p.secondary):
            k = next(k for k in p.secondary if rx.search(k))
            groups[code] = [{"kind": "error", "msg": k, "file": None, "line": None, "col": None, "target": None,
                             "step": None, "loc": p.secondary[k][1], "notes": [], "code": code}]
    steps_with_issue = set(it["step"] for it in p.issues if it["step"] is not None)
    findings = []

    def script_output(items):
        for it in items:
            if it["step"] is None:
                continue
            step = p.steps[it["step"]]
            if step["verb"] != "PhaseScriptExecution":
                continue
            msgs = set(x["msg"] for x in items)
            lines = [x for x in step["out"] if x not in msgs and not any(m in x for m in msgs)][-4:]
            if lines:
                return ["Output of '%s' before the error:" % script_name(step["detail"])] + [
                    "  `%s`" % clip(x, 200) for x in lines]
        return []

    def finding(code, items, title=None, explain=None, fixes=None, evidence=None, severity="error"):
        if code in RULE:
            r = RULE[code]
            prio, title0, explain0, fixes0 = r[1], r[4], r[5], r[6]
        else:
            prio, title0, explain0 = EXTRA[code]
            fixes0 = []
        targets = []
        for it in items:
            if it.get("target") and it["target"] not in targets:
                targets.append(it["target"])
        t = title or title0
        if targets and code not in ("compile", "other", "test_failures"):
            t += " (target %s)" % ", ".join(targets[:3])
        first = min((it["loc"] for it in items), default=("", 0), key=lambda x: (p.files.index(x[0])
                                                                                 if x[0] in p.files else 0, x[1]))
        if evidence is None:
            evidence = []
            for it, n in unique(items, lambda x: (x["msg"], x["file"], x["line"]))[:max_lines]:
                evidence.append("%s%s (%s)%s" % (src(it), clip(it["msg"]), where(it, multi),
                                                 (" x%d" % n) if n > 1 else ""))
            rest = len(unique(items, lambda x: (x["msg"], x["file"], x["line"]))) - max_lines
            if rest > 0:
                evidence.append("... and %d more" % rest)
            evidence.extend(script_output(items))
        findings.append({"code": code, "severity": severity, "priority": prio, "title": t,
                         "explain": explain or explain0, "evidence": evidence, "fixes": fixes if fixes is not None
                         else list(fixes0), "count": len(items), "targets": targets, "first": first})

    for code, items in groups.items():
        if code == "undefined_symbols":
            ev = []
            kinds = OrderedDict()
            syms = list(p.undef.items())
            for sym, refs in syms[:max_lines]:
                kind, what = demangle_hint(sym)
                kinds.setdefault(kind, []).append(what)
                label = {"objc": " (Objective-C class %s)" % what, "swift": " (Swift, module %s)" % what}.get(kind, "")
                r = ", ".join(sorted(set(os.path.basename(x) for x in refs))[:3])
                ev.append("`%s`%s%s" % (sym, label, (", referenced from " + r) if r else ""))
            for sym, refs in syms[max_lines:]:
                kinds.setdefault(demangle_hint(sym)[0], []).append(demangle_hint(sym)[1])
            if len(syms) > max_lines:
                ev.append("... and %d more symbols" % (len(syms) - max_lines))
            if not syms:
                ev.append("The symbol names are not in this log (only `%s`); get the raw xcodebuild log to see them."
                          % clip(items[0]["msg"], 80))
            if p.undef_arch:
                ev.append("Architecture: %s" % ", ".join(sorted(set(p.undef_arch))))
            fx = []
            if "objc" in kinds:
                fx.append("Objective-C classes (%s): the framework or pod that defines them is not linked to this "
                          "target; with CocoaPods check the target block in the Podfile, then `pod install`."
                          % ", ".join(kinds["objc"][:4]))
            if "swift" in kinds:
                fx.append("Swift symbols from %s: that module is imported but not linked to this target, or a binary "
                          "framework was built against a different version of it." % ", ".join(
                              sorted(set(kinds["swift"]))[:4]))
            if "swift_runtime" in kinds:
                fx.append("Swift runtime symbols in an Objective-C target: add one empty .swift file to the app target "
                          "(accept the bridging header) so Xcode links the Swift libraries.")
            if "cpp" in kinds:
                fx.append("C++ symbols: link the C++ library (`-lc++` in Other Linker Flags) or rename the calling "
                          "file to .mm.")
            if "main" in kinds:
                fx.append("`_main`: the target has no entry point; check that the `@main` type or main.m is in the "
                          "target.")
            if any(re.search(r"Tests?\b|Tests?\.o|Tests?/", x) for refs in p.undef.values() for x in refs):
                fx.append("Referenced from test code: set the test target's Host Application (TEST_HOST and "
                          "BUNDLE_LOADER) or link the library to the test target too.")
            if "x86_64" in p.undef_arch:
                fx.append("x86_64 on an Apple Silicon Mac: something builds the Intel simulator slice; see the "
                          "architecture advice in references/xcode-builds.md.")
            finding(code, items, title="Undefined symbols when linking: %d symbol%s" % (
                max(len(syms), 1), "" if len(syms) == 1 else "s"), evidence=ev, fixes=fx + list(RULE[code][6]))
        elif code == "duplicate_symbols":
            ev = []
            for sym, paths in list(p.dups.items())[:max_lines]:
                names = [os.path.basename(x) for x in paths if x]
                ev.append("`%s` in %s" % (sym, " and ".join(names[:3]) or "two objects"))
            if not p.dups:
                ev.append("The symbol names are not in this log; get the raw xcodebuild log to see them.")
            finding(code, items, title="Duplicate symbols when linking: %d symbol%s" % (
                max(len(p.dups), 1), "" if len(p.dups) == 1 else "s"), evidence=ev)
        elif code == "destination":
            ev = []
            for d in p.dest["requested"][:1]:
                ev.append("Requested: " + ", ".join("%s %s" % (k, v) for k, v in d.items()))
            sims = []
            for d in p.dest["available"]:
                if "Simulator" in d.get("platform", "") and d.get("name"):
                    sim = (d["name"], d.get("platform", "").replace(" Simulator", ""), d.get("OS", "?"))
                    if sim not in sims:
                        sims.append(sim)
            if sims:
                ev.append("Available simulators: " + ", ".join("%s (%s %s)" % x for x in sims[:8]) +
                          (" ..." if len(sims) > 8 else ""))
            elif p.dest["available"]:
                ev.append("Available: " + ", ".join(d.get("name", "?") for d in p.dest["available"][:6]))
            for d in p.dest["ineligible"][:3]:
                ev.append("Ineligible: %s - %s" % (d.get("name", "?"), d.get("error", "?")))
            pick = next((x for x in sims if x[0].startswith("iPhone")), sims[0] if sims else ("iPhone 16", "iOS", ""))
            fx = ["Use a destination from the list, e.g. `-destination 'platform=%s Simulator,name=%s,OS=latest'`."
                  % (pick[1], pick[0]),
                  "List them yourself with `xcrun simctl list devices available`; simulators depend on the selected "
                  "Xcode, so a CI image update or another Xcode changes them."]
            missing = [d.get("error", "") for d in p.dest["ineligible"] if "not installed" in d.get("error", "")]
            if not sims:
                fx.append("No simulators are available: install the platform with `xcodebuild -downloadPlatform iOS` "
                          "(or the platform you build for).")
            elif missing:
                fx.append("The ineligible destinations say a platform is not installed; device builds and archives "
                          "need it: `xcodebuild -downloadPlatform iOS`.")
            if p.cmd and p.cmd.get("destination"):
                ev.insert(0, "Command used `-destination '%s'`" % p.cmd["destination"])
            finding(code, items, evidence=ev, fixes=fx)
        elif code == "multiple_commands":
            ev = []
            fx = []
            products = []
            for it, n in unique(items, lambda x: x["msg"])[:max_lines]:
                m = re.search(r"Multiple commands produce '([^']+)'", it["msg"])
                prod = m.group(1) if m else it["msg"]
                products.append(prod)
                short = re.sub(r".*?/([^/]+\.(?:app|appex|framework)/.*)$", r"\1", prod)
                ev.append("`%s` (%s)" % (short, where(it, multi)))
                for note in it["notes"][:3]:
                    note = re.sub(r"'/[^']*?/([^/']+\.(?:app|appex|framework)/[^']*)'", r"'\1'", note)
                    note = re.sub(r"'/[^']*/([^/']+/[^/']+)'", r"'\1'", note)
                    ev.append("  " + clip(note, 200))
            if any(x.endswith("Info.plist") for x in products):
                fx.append("`Info.plist`: remove it from the target's Copy Bundle Resources phase; it is processed "
                          "through `INFOPLIST_FILE`.")
            fx.append("Two resources with the same file name (from different folders or pods): rename one, or "
                      "remove the duplicate from Copy Bundle Resources.")
            fx.append("A file listed twice in Compile Sources or Copy Bundle Resources: remove the extra entry.")
            finding(code, items, evidence=ev, fixes=fx)
        elif code == "no_such_module":
            mods = OrderedDict()
            for it in items:
                m = re.search(r"(?:[Nn]o such module|[Mm]odule|module dependency:) '([^']+)'|'([^']+)' file not found",
                              it["msg"])
                name = (m.group(1) or m.group(2)) if m else it["msg"]
                mods.setdefault(name, []).append(it)
            ev = []
            for name, its in list(mods.items())[:max_lines]:
                ev.append("`%s` in %s(%s)" % (name, src(its[0]), where(its[0], multi)))
            fx = []
            uses_project = p.cmd and p.cmd.get("project") and not p.cmd.get("workspace")
            if uses_project:
                ev.append("The command builds `-project %s`; with CocoaPods it must build the `.xcworkspace`."
                          % p.cmd["project"])
            fx.append("With CocoaPods, build the `.xcworkspace` (CI: `-workspace`, not `-project`) after `pod install`.")
            fx.append("Check the module is set up for this target: the target's block in the Podfile, or 'Frameworks, "
                      "Libraries, and Embedded Content' for Swift packages.")
            fx.append("Fails only in Release, archive or a custom configuration: CocoaPods needs `project 'App', "
                      "'Staging' => :release` in the Podfile for custom configuration names; compare the search paths "
                      "of the configurations.")
            if any("GeneratedPluginRegistrant" in (it["file"] or "") or it.get("target") == "Runner" for it in items):
                fx.insert(0, "Flutter: run `flutter pub get`, then `pod install --repo-update` in `ios/`; if CocoaPods "
                             "says a plugin needs a higher minimum deployment target, raise `platform :ios` in "
                             "`ios/Podfile` to it.")
            if any(re.search(r"React|RCT|Expo", n) for n in mods):
                fx.insert(0, "React Native: run `npm install` (or yarn) and then `pod install` in `ios/`.")
            finding(code, items, title="Module or header not found: %s" % ", ".join(list(mods)[:3]), evidence=ev,
                    fixes=fx)
        elif code == "library_not_found":
            libs = []
            for it in items:
                m = re.search(r"-l(\S+)|library '([^']+)'|framework (?:not found |')([^'\s]+)|file not found: (\S+)",
                              it["msg"])
                name = next((g for g in m.groups() if g), it["msg"]) if m else it["msg"]
                if name not in libs:
                    libs.append(name)
            ev = ["`%s` (%s)" % (clip(it["msg"], 200), where(it, multi)) for it, n in
                  unique(items, lambda x: x["msg"])[:max_lines]]
            fx = []
            pods = any(x.startswith("Pods") or x.startswith("-lPods") for x in libs)
            if pods:
                fx.append("`Pods-...` not found: build the `.xcworkspace`, not the `.xcodeproj`, after `pod install`.")
                if p.cmd and p.cmd.get("project") and not p.cmd.get("workspace"):
                    ev.append("The command builds `-project %s`, so the Pods project is not built." % p.cmd["project"])
            fx.append("Check Library Search Paths and Framework Search Paths, and that the library is built for this "
                      "platform and configuration.")
            fx.append("A library removed from the project may still be in Link Binary With Libraries or Other Linker "
                      "Flags (`-l...`, `-framework ...`): remove it there.")
            finding(code, items, title="Library or framework not found: %s" % ", ".join(libs[:3]), evidence=ev,
                    fixes=fx)
        elif code == "sandbox":
            ev = []
            for it, n in unique(items, lambda x: x["msg"])[:max_lines]:
                m = re.search(r"Sandbox: ([\w.+-]+)\(\d+\) deny\(\d+\) ([\w-]+) (.+)$", it["msg"])
                if m:
                    ev.append("`%s` was denied %s on `%s` (%s)" % (m.group(1), m.group(2), clip(m.group(3), 160),
                                                                where(it, multi)))
                else:
                    ev.append("%s (%s)" % (clip(it["msg"]), where(it, multi)))
            finding(code, items, evidence=ev)
        elif code == "compiler_crash":
            ev = []
            for f, ln in p.crash_files[:3]:
                ev.append("The compiler was working on `%s%s`" % (os.path.basename(f), (":" + ln) if ln else ""))
            msgs = [it for it, n in unique(items, lambda x: x["msg"])]
            useful = [it for it in msgs if not re.match(r"^(?:Stack dump:|Please submit a bug report)", it["msg"])]
            for it in (useful or msgs)[:4]:
                ev.append("%s (%s)" % (clip(it["msg"], 200), where(it, multi)))
            finding(code, items, evidence=ev)
        elif code == "deployment_target":
            ev = None
            if p.old_targets:
                ev = []
                for it, n in unique(items, lambda x: x["msg"])[:max_lines]:
                    ev.append("%s (%s)" % (clip(it["msg"]), where(it, multi)))
                ev.append("Targets below the supported minimum: " + ", ".join(
                    "%s (%s)" % (k, v[0]) for k, v in list(p.old_targets.items())[:8]))
            finding(code, items, evidence=ev)
        elif code == "test_failures":
            ev = []
            for it, n in unique(items, lambda x: (x["msg"], x["file"], x["line"]))[:max_lines]:
                m = re.match(r"^-\[([\w.]+) (\w+)\] : (.*)$", it["msg"])
                if m:
                    ev.append("`%s.%s` %s: %s" % (m.group(1).split(".")[-1], m.group(2),
                                                  src(it).strip() or "", clip(m.group(3), 200)))
                else:
                    ev.append("%s%s" % (src(it), clip(it["msg"], 200)))
            finding(code, items, title="Unit tests failed: %d assertion%s" % (len(items), "" if len(items) == 1 else
                                                                                 "s"), evidence=ev)
        elif code == "compile":
            by_file = OrderedDict()
            for it in items:
                by_file.setdefault(it["file"], []).append(it)
            ev = []
            shown = 0
            for f, its in by_file.items():
                for it, n in unique(its, lambda x: (x["msg"], x["line"])):
                    if shown >= max_lines:
                        break
                    ev.append("%s%s (%s)" % (src(it), clip(it["msg"], 200), where(it, multi)))
                    shown += 1
            total = len(unique(items, lambda x: (x["msg"], x["file"], x["line"])))
            if total > shown:
                ev.append("... and %d more" % (total - shown))
            fx = ["Fix the first error in each file first; the ones after it often follow from it."]
            for rx, hint in COMPILE_HINTS:
                if any(rx.search(it["msg"]) for it in items):
                    fx.append(hint)
            targets = []
            for it in items:
                if it.get("target") and it["target"] not in targets:
                    targets.append(it["target"])
            names = [os.path.basename(f) for f in by_file]
            finding(code, items, title="Compile errors: %d in %s%s" % (
                total, ", ".join(names[:3]) + (" and %d more files" % (len(names) - 3) if len(names) > 3 else ""),
                (" (target %s)" % ", ".join(targets[:3])) if targets else ""), evidence=ev, fixes=fx)
        elif code == "other":
            finding(code, items, fixes=["Read these in order; the first one is usually the cause.",
                                        "Search the exact message together with the tool that printed it."])
        else:
            finding(code, items)

    for sf in p.script_failures:
        step = sf["step"]
        if step is not None and step["n"] in steps_with_issue:
            continue
        if step is None and any(f["severity"] == "error" for f in findings):
            continue
        name = script_name(step["detail"]) if step else "?"
        ev = []
        if step and step["out"]:
            ev.append("Last lines the script printed:")
            for line in step["out"][-6:]:
                ev.append("  `%s`" % clip(line, 200))
        else:
            ev.append("The script's own output is not in this log (xcpretty and fastlane hide it); see the raw log.")
        title = "Run Script phase '%s' failed" % name if step else "A Run Script build phase failed"
        if step and step.get("target"):
            title += " (target %s)" % step["target"]
        prio, _, explain = EXTRA["script_failed"]
        findings.append({"code": "script_failed", "severity": "error", "priority": prio, "title": title,
                         "explain": explain, "evidence": ev, "count": 1,
                         "targets": [step["target"]] if step and step.get("target") else [], "first": sf["loc"],
                         "fixes": ["The last lines the script printed (above) are its own error; fix that.",
                                   "Run the script by hand from the project folder to see all of it (Build Phases > "
                                   "the Run Script phase).",
                                   "Tools the script needs (node, swiftlint, firebase, sentry-cli) must be found with "
                                   "Xcode's minimal PATH: use full paths or extend PATH at the top of the script."]})

    failed = any("FAILED" in m or "INTERRUPTED" in m for m in p.markers) or bool(p.failed_cmds) or bool(
        p.script_failures) or any(re.search(r"exit(?:ed with)? (?:error )?code|Exit status|Failed to build|"
                                            r"Could not build|Error building", k, re.I) for k in p.secondary)
    if failed and not any(f["severity"] == "error" for f in findings):
        ev = ["Seen: " + "; ".join("`%s`" % clip(k, 120) for k in list(p.secondary)[:4])] if p.secondary else []
        fx = ["Get the raw xcodebuild output: rerun without xcpretty/xcbeautify, or keep it with `| tee build.log`.",
              "fastlane gym keeps the raw log in `~/Library/Logs/gym/` (or `buildlog_path`)%s; run this script on it."
              % ((": `%s`" % p.gym_log) if p.gym_log else ""),
              "Or add `-resultBundlePath build.xcresult` and read the errors with `xcrun xcresulttool get build-results "
              "--path build.xcresult` (Xcode 16+)."]
        prio, title, explain = EXTRA["no_error_found"]
        findings.append({"code": "no_error_found", "severity": "error", "priority": prio, "title": title,
                         "explain": explain, "evidence": ev, "fixes": fx, "count": 1, "targets": [],
                         "first": ("", 0)})
    if p.old_targets and "deployment_target" not in groups:
        prio, title, explain = EXTRA["old_deployment_target"]
        findings.append({"code": "old_deployment_target", "severity": "info", "priority": prio, "title": title,
                         "explain": explain,
                         "evidence": ["%s: %s (minimum %s)" % (k, v[0], v[1]) for k, v in
                                      list(p.old_targets.items())[:max_lines]],
                         "fixes": ["Raise `IPHONEOS_DEPLOYMENT_TARGET` for these targets; for pods use a Podfile "
                                   "`post_install` hook (see references/xcode-builds.md)."],
                         "count": len(p.old_targets), "targets": list(p.old_targets), "first": ("", 0)})

    sev = {"error": 0, "warning": 1, "info": 2}
    order = {f: i for i, f in enumerate(p.files)}
    findings.sort(key=lambda f: (sev[f["severity"]], f["priority"], order.get(f["first"][0], 0), f["first"][1]))
    root = findings[0] if findings and findings[0]["severity"] == "error" else None
    if root:
        root["root"] = True
    for f in findings:
        f.pop("priority", None)
        f["first"] = {"file": f["first"][0], "line": f["first"][1]}

    context = OrderedDict()
    if p.cmd:
        for k in ("action", "workspace", "project", "scheme", "configuration", "destination", "sdk"):
            if p.cmd.get(k):
                context[k] = " ".join(p.cmd[k]) if isinstance(p.cmd[k], list) else p.cmd[k]
    if p.xcode:
        context["xcode"] = p.xcode
    tools = sorted(p.tools)
    errors = len(issues)
    result = OrderedDict()
    result["files"] = p.files
    result["lines"] = p.lines
    result["tools"] = tools
    result["context"] = context
    result["outcome"] = p.markers[-1] if p.markers else ("failed" if (failed or root) else "no failure marker")
    result["failed"] = bool(failed or root)
    result["errors"] = errors
    result["warnings"] = sum(p.warnings.values())
    result["verdict"] = make_verdict(root, findings, failed, p.markers)
    result["findings"] = findings
    result["failed_commands"] = p.failed_cmds
    result["repeats"] = [{"message": k, "count": v[0]} for k, v in p.secondary.items()]
    return result


def make_verdict(root, findings, failed, markers):
    if root:
        v = root["title"]
        if root["fixes"]:
            v += ". First fix: " + root["fixes"][0]
        return v
    if failed:
        return "The build failed, but no error line was found."
    if markers and "SUCCEEDED" in markers[-1]:
        return "%s: no errors, nothing to fix." % markers[-1].strip("* ").capitalize()
    return "No build errors found."


def to_markdown(res):
    out = ["# Xcode build failure report", ""]
    out.append("**Verdict:** " + res["verdict"])
    out.append("")
    desc = "Read %s (%d lines%s)." % (", ".join(os.path.basename(f) for f in res["files"]), res["lines"],
                                      ("; " + ", ".join(res["tools"])) if res["tools"] else "")
    ctx = res["context"]
    if ctx:
        bits = []
        for k in ("action", "workspace", "project", "scheme", "configuration", "destination", "sdk", "xcode"):
            if ctx.get(k):
                bits.append(("Xcode %s" % ctx[k]) if k == "xcode" else ("%s %s" % (k, ctx[k])))
        desc += " Build: " + ", ".join(bits) + "."
    desc += " Outcome: %s. %d error line%s, %d warning%s, %d failed build command%s." % (
        res["outcome"], res["errors"], "" if res["errors"] == 1 else "s", res["warnings"],
        "" if res["warnings"] == 1 else "s", len(res["failed_commands"]), "" if len(res["failed_commands"]) == 1 else "s")
    out.append(desc)
    out.append("")
    if res["findings"]:
        out.append("## Findings")
        out.append("")
        for i, f in enumerate(res["findings"], 1):
            tag = "root cause" if f.get("root") else f["severity"]
            out.append("### %d. [%s] %s" % (i, tag, f["title"]))
            out.append("")
            out.append(f["explain"])
            out.append("")
            for e in f["evidence"]:
                out.append(("  - " + e.strip()) if e.startswith("  ") else ("- " + e))
            if f["fixes"]:
                out.append("")
                out.append("Fix:")
                out.append("")
                for x in f["fixes"]:
                    out.append("- " + x)
            out.append("")
    if res["failed_commands"]:
        out.append("## Failed build commands")
        out.append("")
        out.append("| Step | What | Target |")
        out.append("|---|---|---|")
        for c in res["failed_commands"]:
            out.append("| %s | %s | %s |" % (c["step"], c["what"].replace("|", "/"), c["target"] or "-"))
        out.append("")
    if res["repeats"]:
        out.append("## Lines that only repeat the failure")
        out.append("")
        out.append("These say that a step failed, not why; the findings above are the cause.")
        out.append("")
        for r in res["repeats"][:10]:
            out.append("- `%s`%s" % (clip(r["message"], 160).replace("`", "'"),
                                      (" x%d" % r["count"]) if r["count"] > 1 else ""))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def analyse(paths, max_lines=8):
    p = Parser()
    for path in paths:
        p.feed(open_text(path), path)
    if not p.issues and not p.markers and not p.failed_cmds and not p.secondary and p.hint_lines == 0:
        raise InputError("No Xcode build output found in %s. Expected the output of xcodebuild, fastlane gym, "
                         "`flutter build ios` or `react-native run-ios`: lines like '** BUILD FAILED **', "
                         "'/path/File.swift:12:5: error: ...' or 'ld: library not found for -lPods-App'."
                         % ", ".join(paths))
    if p.hint_lines == 0 and not p.markers and not p.steps:
        raise InputError("%s has error lines but nothing from an Xcode build (no xcodebuild command, target, Swift or "
                         "Objective-C file, or BUILD FAILED marker). Pass the iOS/macOS build log." % ", ".join(paths))
    return build(p, max_lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find the real error in a failed Xcode build log.")
    ap.add_argument("files", nargs="+", help="build logs (.gz ok); - reads stdin")
    ap.add_argument("--max", type=int, default=8, help="evidence lines per finding (default 8)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    try:
        res = analyse(args.files, max(1, args.max))
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if args.json else to_markdown(res), end="" if not args.json else "\n")
    return 1 if res["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
