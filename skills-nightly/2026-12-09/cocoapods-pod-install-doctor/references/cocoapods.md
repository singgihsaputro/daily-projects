# CocoaPods errors: causes and fixes

## Reading "could not find compatible versions"

```
[!] CocoaPods could not find compatible versions for pod "Firebase/CoreOnly":
  In snapshot (Podfile.lock):
    Firebase/CoreOnly (= 10.18.0)

  In Podfile:
    firebase_core (from `.symlinks/plugins/firebase_core/ios`) was resolved to 2.32.0, which depends on
      Firebase/CoreOnly (= 10.25.0)
```

- **In snapshot (Podfile.lock)** is what the lockfile pins. If only this side disagrees, the lockfile
  is stale: `pod update <pod>` (the root name, e.g. `Firebase`, updates every subspec).
- **In Podfile** lists one chain per library that needs the pod. Two chains that cannot both be met
  mean two libraries are out of step: update the older one. In Flutter the chain starts at a plugin
  (`.symlinks/plugins/<plugin>`); in React Native at a package in `node_modules`.
- If the block ends with "Specs satisfying ... required a higher minimum deployment target", it is not
  a version conflict: raise `platform :ios`.

How the script compares requirements (RubyGems rules):

| Requirement | Means |
|---|---|
| `= 1.2.3` | exactly 1.2.3 |
| `~> 1.2` | >= 1.2 and < 2.0 |
| `~> 1.2.3` | >= 1.2.3 and < 1.3 |
| `>= 1.2`, `<`, `<=`, `>` | as written |
| `a, b` | both must hold |

## Errors the script recognises

| Message (start) | Cause | Fix |
|---|---|---|
| could not find compatible versions | see above | update the library that is behind, or `pod update <pod>` for a stale lockfile |
| Specs satisfying ... higher minimum deployment target | pod needs a newer iOS | raise `platform :ios` and the app target's deployment target |
| Unable to find a specification for | typo, old local index, private pod without its source | fix the name, `pod install --repo-update`, add the private `source` |
| None of your spec sources contain a spec satisfying | version never released or index old | `pod install --repo-update`, check `pod trunk info <pod>` |
| CDN: trunk URL couldn't be downloaded | network or proxy | retry, set the proxy, cache `~/.cocoapods/repos` on CI |
| Error installing | source download failed | read the next lines: curl, checksum or git credentials |
| Generated.xcconfig must exist | Flutter files not generated | `flutter pub get` first |
| cannot load ... node_modules | React Native JS deps missing | `npm install` (or `yarn`) first |
| ffi_c.bundle / incompatible architecture | ffi gem built for the other CPU | CocoaPods from Homebrew or rbenv/asdf; not under Rosetta |
| uninitialized constant ActiveSupport::LoggerThreadSafeLevel::Logger | concurrent-ruby 1.3.5 with older activesupport 7.0 | `gem 'concurrent-ruby', '< 1.3.4'` in the Gemfile, or activesupport 7.0.8.7+ |
| requires Ruby version | Ruby too old (system Ruby 2.6) | current Ruby via Homebrew or rbenv/asdf |
| Unicode Normalization not appropriate for ASCII-8BIT | locale not UTF-8 | `export LANG=en_US.UTF-8` |
| Unable to find compatibility version string for object version | project saved by newer Xcode | CocoaPods 1.16+, or an older project format |
| lockfile ... higher than the version of the current executable | CocoaPods older than the lockfile's | same CocoaPods everywhere, pinned in a Gemfile |
| The sandbox is not in sync with the Podfile.lock | `pod install` not run after a change | `pod install`, open the .xcworkspace |
| SDK does not contain 'libarclite' | a pod targets iOS < 11 on Xcode 14.3+ | post_install raising IPHONEOS_DEPLOYMENT_TARGET |
| DT_TOOLCHAIN_DIR cannot be used to evaluate | CocoaPods < 1.13 on Xcode 15+ | update CocoaPods, `pod install` |
| Sandbox: rsync ... deny(1) file-write | ENABLE_USER_SCRIPT_SANDBOXING on | set User Script Sandboxing to No |
| Multiple commands produce | two pods copy the same file | update the pods; remove the app's duplicate copy |
| transitive dependencies that include statically linked binaries | dynamic frameworks with static binaries | `use_frameworks! :linkage => :static` |
| Swift pods cannot yet be integrated as static libraries | dependency without module map | `use_modular_headers!` or static frameworks |
| Unable to determine Swift version | pod without swift_version | update the pod or set SWIFT_VERSION in post_install |
| No such module / Module '...' not found | Pods not built with the app | `pod install`, open the .xcworkspace |
| building for iOS Simulator, but linking in object file built for iOS | binary without arm64 simulator slice | a version with an XCFramework |
| target overrides the `X` build setting | app target hides CocoaPods' value | add `$(inherited)` |
| Automatically assigning platform | Podfile sets no platform | add `platform :ios, '<version>'` |

## Checks on versions (`pod env`)

- Xcode 15+ with CocoaPods below 1.13: DT_TOOLCHAIN_DIR errors.
- Xcode 16+ with CocoaPods below 1.16: project format 70 may be unreadable.
- CocoaPods older than the one in `Podfile.lock` (`COCOAPODS:` line).
- CocoaPods running on macOS's Ruby 2.6 (`Ruby lib dir : /System/Library/...`).

## Checks on the Podfile

- `platform :ios` missing, or below 12.0 (the lowest Xcode 15 and later build for).
- `post_install` setting IPHONEOS_DEPLOYMENT_TARGET below the platform.
- `pod 'X', :git => ...` without `:tag` or `:commit`.
- `source 'https://github.com/CocoaPods/Specs.git'` (the full git clone; the CDN is the default).

## Flutter and React Native

- Flutter: run `flutter pub get` before `pod install`; the Podfile reads Generated.xcconfig. FlutterFire
  plugins from one release share one Firebase SDK version, so upgrade them together
  (`flutter pub upgrade --major-versions <plugins>`), then `cd ios && pod update Firebase`.
  The default Flutter Podfile has the platform line commented out.
- React Native: run `npm install` (or `yarn`) before `cd ios && bundle exec pod install`. Packages of
  one family (for example every `@react-native-firebase/*`) must share one version.

## CocoaPods trunk read-only

CocoaPods announced that its trunk would become read-only on 2 December 2026. Existing pod versions keep
installing; libraries that stopped publishing pods ship new releases only as Swift packages. When a pod
has no newer version, check whether the library moved to Swift Package Manager.
