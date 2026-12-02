# Known duplicate-class causes

Why each known clash happens and the fix the analyzer prints. Prefer the first fix
listed; excludes are the fallback.

## Kotlin stdlib jdk7/jdk8 split

`Duplicate class kotlin.collections.jdk8.CollectionsJDK8Kt found in modules
kotlin-stdlib-1.8.x and kotlin-stdlib-jdk8-1.6.x`

Kotlin 1.8 moved the contents of `kotlin-stdlib-jdk7` and `kotlin-stdlib-jdk8` into
`kotlin-stdlib`. A library built with an older Kotlin still depends on the old
artifacts at the old version, which still contain the classes. From 1.8 on, those
artifacts are empty, so aligning all Kotlin artifacts to one version fixes it:

```kotlin
dependencies {
    implementation(platform("org.jetbrains.kotlin:kotlin-bom:1.9.22"))  // your Kotlin version
}
```

## Guava and listenablefuture

`Duplicate class com.google.common.util.concurrent.ListenableFuture found in modules
guava-20.0 and listenablefuture-1.0`

AndroidX (WorkManager, CameraX, Room, ...) depends on
`com.google.guava:listenablefuture:1.0`, a jar with just that interface. Guava 27+
depends on `listenablefuture:9999.0-empty-to-avoid-conflict-with-guava`, an empty
jar, so Gradle picks the higher, empty version and the clash disappears. Older Guava
(or a jar that bundles it) has no such dependency. Upgrade Guava to a current
`-android` version, or add the empty artifact yourself.

## AndroidX artifacts at different versions

`Duplicate class androidx.lifecycle.DefaultLifecycleObserver found in modules
lifecycle-common-java8-2.4.0 and lifecycle-common-2.6.1`

AndroidX moves classes between artifacts of one library and leaves the old artifact
empty from that version on. Examples: Lifecycle 2.6 moved `DefaultLifecycleObserver`
from `lifecycle-common-java8` into `lifecycle-common`, and merged the `-ktx`
artifacts (`lifecycle-viewmodel-ktx`, ...) into their main artifacts. If one of
them stays at an older version, both copies are on the classpath. Declare the older
artifact explicitly at the newer version, or use the library's BOM where it has one
(Compose, Firebase).

## Old Android Support Library next to AndroidX

A dependency still depends on `com.android.support:*`. Either update that dependency
to an AndroidX version, or turn on Jetifier (`android.enableJetifier=true`), which
rewrites it at build time and slows every build.

## Bouncy Castle jdk15on next to jdk18on

Bouncy Castle renamed `bcprov-jdk15on`, `bcpkix-jdk15on`, ... to `*-jdk18on` in
1.71. Keep the jdk18on artifacts and exclude the jdk15on ones everywhere.

## protobuf-java next to protobuf-javalite

Full protobuf and the lite runtime share class names. Android apps use
`protobuf-javalite`; exclude `protobuf-java`. If a library truly needs full
protobuf, ask its maintainers for a lite build.

## Local jars

A jar in `libs/` (often an old copy of an SDK) next to the same library from Maven.
Remove the jar, or keep it and exclude the Maven artifact.

## Anything else

When two unrelated artifacts ship the same package, one bundles the other. Exclude
the copy that arrives as a transitive dependency of a direct one:

```kotlin
implementation("com.acme:payments-sdk:2.4.0") {
    exclude(group = "com.squareup.okio", module = "okio-jvm")
}
```

Check the result at runtime: if the bundled copy is older than what other libraries
expect, you get `NoSuchMethodError`. Then ask the vendor for an unshaded build.
