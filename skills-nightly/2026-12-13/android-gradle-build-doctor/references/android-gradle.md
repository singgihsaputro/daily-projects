# Android Gradle reference

## Which version lives where

| Setting | File | Example |
|---|---|---|
| Gradle | `gradle/wrapper/gradle-wrapper.properties` | `distributionUrl=https\://services.gradle.org/distributions/gradle-8.7-bin.zip` |
| AGP | `settings.gradle(.kts)` plugins block, root `build.gradle` buildscript, or `libs.versions.toml` | `id("com.android.application") version "8.5.2" apply false`, `agp = "8.5.2"` |
| Kotlin | same places | `id("org.jetbrains.kotlin.android") version "2.0.21"`, `ext.kotlin_version = '1.9.24'` |
| JDK that runs Gradle | `JAVA_HOME`, Android Studio's Gradle JDK, `org.gradle.java.home` in gradle.properties | `./gradlew --version` shows it as `JVM:` |
| compileSdk, minSdk, targetSdk | module `build.gradle(.kts)` android block | Flutter defaults: `flutter.compileSdkVersion`, `flutter.minSdkVersion` |
| NDK | module android block `ndkVersion` | installed under `$ANDROID_HOME/ndk/<version>` |
| Daemon memory | `gradle.properties` | `org.gradle.jvmargs=-Xmx4g -XX:MaxMetaspaceSize=1g -Dfile.encoding=UTF-8` |

Flutter keeps the Android project in `android/`; React Native in `android/` too, with versions in
`android/build.gradle` (`ext { minSdkVersion = ...; compileSdkVersion = ... }`).

## AGP, Gradle and JDK

| AGP | Minimum Gradle | Minimum JDK |
|---|---|---|
| 8.11 - 8.13 | 8.13 | 17 |
| 8.9 - 8.10 | 8.11.1 | 17 |
| 8.8 | 8.10.2 | 17 |
| 8.7 | 8.9 | 17 |
| 8.5 - 8.6 | 8.7 | 17 |
| 8.4 | 8.6 | 17 |
| 8.3 | 8.4 | 17 |
| 8.2 | 8.2 | 17 |
| 8.0 - 8.1 | 8.0 | 17 |
| 7.4 | 7.5 | 11 |
| 7.3 | 7.4 | 11 |
| 7.2 | 7.3.3 | 11 |
| 7.1 | 7.2 | 11 |
| 7.0 | 7.0 | 11 |

Gradle can run on a JDK only from a certain Gradle version on:

| JDK | First Gradle that runs on it | Class file major version |
|---|---|---|
| 11 | 5.0 | 55 |
| 17 | 7.3 | 61 |
| 21 | 8.5 | 65 |
| 22 | 8.8 | 66 |
| 23 | 8.10 | 67 |
| 24 | 8.14 | 68 |
| 25 | 9.1.0 | 69 |

"Unsupported class file major version 65" therefore means: Gradle older than 8.5 running on JDK 21. Android
Studio's bundled JDK (jbr) changes with Studio releases, which is why builds break after a Studio update.

compileSdk and AGP: compileSdk 34 needs AGP 8.1.1+, compileSdk 35 needs AGP 8.6+. Raising compileSdk does not
change app behaviour; targetSdk does.

## Reading a Gradle failure

```
FAILURE: Build failed with an exception.        <- or "Build completed with 2 failures." (numbered blocks)
* Where:                                        <- build script and line, for script errors
* What went wrong:
Execution failed for task ':app:checkDebugAarMetadata'.   <- the task
> A failure occurred while executing ...        <- nested causes, deepest is the most specific
   > 3 issues were found when checking AAR metadata: ...
* Try:
```

The real cause is often printed above `FAILURE:` (compiler `e:` lines, manifest merger `Error:` lines, R8
`ERROR:` lines). `--stacktrace` adds the Java stack; the useful line is the last `Caused by:`.

## Common messages

| Message | Meaning | Fix |
|---|---|---|
| Android Gradle plugin requires Java 17 to run | Gradle runs on JDK 11 | Gradle JDK 17 |
| Minimum supported Gradle version is X | wrapper too old for AGP | raise distributionUrl |
| Unsupported class file major version N | Gradle too old for the JDK | JDK 17, or newer Gradle |
| The binary version of its metadata is X, expected version is Y | a library needs Kotlin X | raise the Kotlin plugin to X |
| ksp-A-B is too old for kotlin-C | KSP version tied to Kotlin version | matching KSP release |
| Inconsistent JVM-target compatibility | Java and Kotlin targets differ | same version, or `jvmToolchain(17)` |
| Namespace not specified | AGP 8 needs `namespace` | add it; for plugins upgrade the plugin |
| requires libraries and applications that depend on it to compile against version N | compileSdk too low | `compileSdk = N` |
| uses-sdk:minSdkVersion A cannot be smaller than version B | library minSdk | `minSdk = B` |
| android:exported needs to be explicitly specified | targetSdk 31+ rule | add android:exported |
| Could not find group:name:version | repository missing or version wrong | add repository (JitPack), check version |
| Cannot fit requested classes in a single dex file | 64K methods with minSdk < 21 | minSdk 21 or multidex |
| Duplicate class X found in modules A and B | same class twice | exclude or align versions |
| Missing classes detected while running R8 | compile-only references | rules from missing_rules.txt |
| Keystore was tampered with, or password was incorrect | wrong storePassword | check with keytool |
| resource android:attr/lStar not found | compileSdk below 31 | compileSdk 31+ |
| OutOfMemoryError: Metaspace / Java heap space | daemon too small | org.gradle.jvmargs |

## Snippets

Kotlin DSL, app module:

```kotlin
android {
    namespace = "com.example.app"
    compileSdk = 35
    defaultConfig { minSdk = 23; targetSdk = 35 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { buildConfig = true }
    packaging { jniLibs { pickFirsts += "lib/**/libc++_shared.so" } }
}
```

settings.gradle.kts repositories:

```kotlin
pluginManagement {
    repositories { google(); mavenCentral(); gradlePluginPortal() }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        maven { url = uri("https://jitpack.io") }   // only if a com.github.* library needs it
    }
}
```

Flutter, android/app/build.gradle:

```groovy
android {
    namespace = "com.example.app"
    compileSdk = 35                 // instead of flutter.compileSdkVersion when a plugin needs more
    ndkVersion = "27.0.12077973"    // the highest version plugins ask for
    defaultConfig { minSdk = 23 }   // instead of flutter.minSdkVersion
}
```

Kotlin version alignment when kotlin-stdlib-jdk7/jdk8 duplicates appear:

```kotlin
dependencies { implementation(platform("org.jetbrains.kotlin:kotlin-bom:1.9.24")) }
```

## Useful commands

```bash
./gradlew --version                                   # Gradle and the JVM it runs on
./gradlew :app:dependencies --configuration releaseRuntimeClasspath
./gradlew assembleDebug --stacktrace --info
./gradlew --stop                                      # stop daemons after changing JDK or gradle.properties
sdkmanager --list_installed
yes | sdkmanager --licenses
keytool -list -v -keystore app/upload-keystore.jks
flutter doctor -v                                     # Java version Flutter uses for Gradle
flutter config --jdk-dir=/path/to/jdk-17
```
