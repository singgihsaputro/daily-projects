# Xcode build failures: longer fixes

## Reading an xcodebuild log

- Each build step starts on an unindented line ending in `(in target 'X' from project 'Y')`, for example
  `SwiftCompile normal arm64 Compiling\ HomeView.swift ...`, `Ld ...`, `PhaseScriptExecution [CP]\ Check\ Pods\ Manifest.lock ...`.
  The indented lines under it and the messages after them belong to that step.
- `/path/File.swift:42:17: error: message` is a compiler error; `error: message` without a path comes from a
  tool or script; `ld: ...` is the linker.
- These only say that something failed: `Command X failed with a nonzero exit code`, `linker command failed
  with exit code 1`, `ld: symbol(s) not found`, `** BUILD FAILED **`, `exit code 65` (xcodebuild's code for
  a failed build). Search upwards for the first `error:` instead.
- `The following build commands failed:` at the end lists the failing steps with their targets.
- xcpretty and xcbeautify print `error:` lines with a red cross and drop most other output, including what
  Run Script phases print. fastlane gym saves the raw output in `~/Library/Logs/gym/`.

## CocoaPods

```bash
cd ios            # Flutter and React Native keep the Podfile there
pod install       # after every Podfile change and on every fresh checkout or CI run
```

- Build the `.xcworkspace`, never the `.xcodeproj`, once CocoaPods is used.
- Commit `Podfile.lock`. On CI cache `Pods/` keyed on its hash.
- Custom configuration names (Staging, Beta) need mapping in the Podfile:
  `project 'App', 'Staging' => :release, 'Beta' => :release`.

### post_install hook for deployment targets, bitcode and sandboxing

```ruby
post_install do |installer|
  installer.pods_project.targets.each do |target|
    target.build_configurations.each do |config|
      # libarclite not found, and "deployment target is set to 9.0" warnings
      if config.build_settings['IPHONEOS_DEPLOYMENT_TARGET'].to_f < 12.0
        config.build_settings['IPHONEOS_DEPLOYMENT_TARGET'] = '12.0'
      end
      config.build_settings['ENABLE_BITCODE'] = 'NO'
    end
  end
end
```

Flutter projects already have a `post_install` block calling `flutter_additional_ios_build_settings(target)`;
add the lines inside its loop instead of a second block. Run `pod install` afterwards.

## User Script Sandboxing (Xcode 15+)

`Sandbox: rsync.samba(1234) deny(1) file-write-create ...` or `Sandbox: bash(...) deny(1) file-read-data ...`:

- Target > Build Settings > User Script Sandboxing (`ENABLE_USER_SCRIPT_SANDBOXING`) = No, for the app
  target (and any target with failing scripts).
- Or keep it on and declare each script's Input Files and Output Files (or `.xcfilelist` files).

## React Native: node and .xcode.env

```bash
cd ios
echo "export NODE_BINARY=$(command -v node)" > .xcode.env.local     # not committed
```

`ios/.xcode.env` is committed and usually says `export NODE_BINARY=$(command -v node)`; with nvm, fnm or
asdf the shell Xcode starts does not have their PATH, so `.xcode.env.local` with the full path fixes it. On CI
set up node before the build step.

## Flutter

```bash
flutter clean
flutter pub get
cd ios && pod install --repo-update && cd ..
flutter build ios --config-only     # before opening Xcode or running xcodebuild directly
```

Plugins with a higher minimum iOS version need `platform :ios, '15.5'` (or what they say) at the top of
`ios/Podfile`, and the same `IPHONEOS_DEPLOYMENT_TARGET` in the Runner target.

## Undefined symbols

```
Undefined symbols for architecture arm64:
  "_OBJC_CLASS_$_FIRApp", referenced from:
       in AppDelegate.o
```

- `_OBJC_CLASS_$_Name`: Objective-C class `Name`. The library with it is not linked to this target.
- `_$s9Alamofire7SessionC...`: a Swift symbol; the number before the name is its length, so the module is
  `Alamofire`.
- `__swift_FORCE_LOAD_$_swiftCompatibility56` and other `swift_` symbols in an Objective-C app: add one empty
  `.swift` file to the app target so Swift's libraries are linked.
- `__Z...`, `std::`: C++; add `-lc++` or rename the caller to `.mm`.
- Find the library that has it: `nm -gU libFoo.a | grep FIRApp`, or for a framework
  `nm -gU Foo.framework/Foo | grep FIRApp`.

## Architectures and XCFrameworks

```bash
lipo -info path/to/libFoo.a                  # architectures in a static library or binary
xcrun vtool -show-build path/to/Foo          # platform (iOS, iOS simulator) and minimum OS per slice
```

"building for iOS Simulator, but linking in object file built for iOS" means a device-only binary; get the
XCFramework release. Remove old Intel-era settings: `EXCLUDED_ARCHS[sdk=iphonesimulator*] = arm64`,
`VALID_ARCHS`, and the same lines in Podfile hooks and xcconfig files.

## Destinations and simulators

```bash
xcrun simctl list devices available
xcodebuild -showdestinations -scheme App -workspace App.xcworkspace
xcodebuild -downloadPlatform iOS            # install the iOS platform/runtime (Xcode 15+)
```

Destination strings: `-destination 'platform=iOS Simulator,name=iPhone 16,OS=latest'`,
`-destination 'generic/platform=iOS'` for archives, `-destination 'platform=macOS'`. Simulator names and OS
versions change with each Xcode and CI image.

## Signing on CI

```bash
security create-keychain -p "$KEYCHAIN_PASSWORD" build.keychain
security set-keychain-settings -lut 21600 build.keychain
security unlock-keychain -p "$KEYCHAIN_PASSWORD" build.keychain
security import cert.p12 -k build.keychain -P "$P12_PASSWORD" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple: -s -k "$KEYCHAIN_PASSWORD" build.keychain
security list-keychains -d user -s build.keychain login.keychain
```

- `errSecInternalComponent`: the keychain is locked or the partition list step is missing.
- "No profiles for 'id' were found": install the profile, or use automatic signing with
  `-allowProvisioningUpdates` and an App Store Connect API key (`-authenticationKeyPath`,
  `-authenticationKeyID`, `-authenticationKeyIssuerID`).
- "Provisioning profile doesn't include signing certificate": the profile was made for another certificate;
  regenerate it or use the matching certificate.
- Capability mismatches: enable the capability on the App ID, then regenerate the profile.

## Swift packages

```bash
xcodebuild -resolvePackageDependencies -workspace App.xcworkspace -scheme App
xcodebuild ... -scmProvider system                 # use the machine's git and SSH setup
xcodebuild ... -skipPackagePluginValidation -skipMacroValidation   # CI: trust plugins and macros
rm -rf ~/Library/Caches/org.swift.swiftpm ~/Library/Developer/Xcode/DerivedData/*/SourcePackages
```

`Package.resolved` lives in `App.xcworkspace/xcshareddata/swiftpm/` (or the project's
`project.xcworkspace`); commit it.

## Swift 6 concurrency

| Message | Usual fix |
|---|---|
| main actor-isolated property 'x' can not be mutated from a nonisolated context | mark the caller `@MainActor`, or hop with `await MainActor.run { ... }` |
| static property 'shared' is not concurrency-safe | `static let shared`, `@MainActor static var`, or `nonisolated(unsafe) static var` |
| sending 'x' risks causing data races | make the type `Sendable`, or do not use it after sending it to another task |
| capture of 'self' with non-sendable type in a `@Sendable` closure | make the type `Sendable` or `@MainActor`, or capture only the values needed |

Settings: `SWIFT_VERSION = 5` with `SWIFT_STRICT_CONCURRENCY = minimal | targeted | complete` lets a project
migrate step by step; `SWIFT_VERSION = 6` makes these errors. Packages: `swift-tools-version: 6.0` defaults to
Swift 6 mode; `swiftLanguageModes: [.v5]` in `Package.swift` keeps Swift 5 mode.

## Build cycles

Xcode reports `Cycle inside App; building could produce unreliable results`. In the target's Build Phases,
move "Embed Foundation Extensions" (or "Embed App Extensions") above Run Script phases; for Flutter, above
"Thin Binary". Give scripts Input and Output Files.

## Clean state

```bash
rm -rf ~/Library/Developer/Xcode/DerivedData/App-*
xcodebuild clean -workspace App.xcworkspace -scheme App
```

Use it after changing Xcode versions, Swift versions or package versions, and before concluding a fix did
not work.
