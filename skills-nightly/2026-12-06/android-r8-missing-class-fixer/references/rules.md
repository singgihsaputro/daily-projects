# R8 rules: what each one does

## Where rules go

- `app/build.gradle.kts`, release build type:
  ```kotlin
  isMinifyEnabled = true
  proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
  ```
- A library module's rules for its users go in `consumerProguardFiles("consumer-rules.pro")`;
  its own `proguard-rules.pro` is not applied to the app.
- Flutter: `android/app/proguard-rules.pro`, referenced from `android/app/build.gradle(.kts)`.
- See every rule R8 actually used: add `-printconfiguration build/outputs/r8-config.txt`.

## Missing classes

| Rule | Safe when |
|---|---|
| `-dontwarn com.google.errorprone.annotations.**`, `-dontwarn javax.annotation.**`, `-dontwarn org.checkerframework.**` | Always: annotations used only at compile time |
| `-dontwarn org.conscrypt.**`, `-dontwarn org.bouncycastle.jsse.**`, `-dontwarn org.openjsse.**` | Always: OkHttp checks for these TLS providers and uses the platform's when absent |
| `-dontwarn org.slf4j.impl.StaticLoggerBinder` | Always: SLF4J 1.x looks for a binding; without one it logs nothing |
| `-dontwarn com.google.android.play.core.**` | The Flutter app doesn't use deferred components. If it does, add `com.google.android.play:feature-delivery` |
| `-dontwarn java.beans.**`, `javax.naming.**`, `java.awt.**` | The app never calls the part of the library that needs desktop Java |
| `-dontwarn io.reactivex...`, `com.google.firebase...` and other libraries | Only after confirming the feature that needs them is never used |

Never silence your own classes or `android.support.*`: the code that uses them
crashes with `NoClassDefFoundError` at runtime. For `android.support.*`, update
the library or set `android.enableJetifier=true`.

`-dontwarn **` and `-ignorewarnings` hide every one of these, including the ones
that crash.

## R8 full mode (default since AGP 8.0)

Full mode removes generic signatures, default constructors and class members it
can't see being used. Code that finds them by reflection breaks.

### Gson

```proguard
-keepattributes Signature
-keep,allowobfuscation,allowshrinking class com.google.gson.reflect.TypeToken
-keep,allowobfuscation,allowshrinking class * extends com.google.gson.reflect.TypeToken
```

Model classes Gson creates by reflection need their constructor and fields:

```proguard
-keep class com.tokomaju.pos.data.model.** { <init>(...); <fields>; }
```

Annotate every field with `@SerializedName("name")` so renaming can't change the
JSON names. Gson 2.11+ ships rules that keep `@SerializedName` fields; the
constructor rule is still needed for classes nothing else instantiates.

### Retrofit

```proguard
-keepattributes Signature, InnerClasses, EnclosingMethod
-keepattributes RuntimeVisibleAnnotations, RuntimeVisibleParameterAnnotations
-keep,allowobfuscation,allowshrinking interface retrofit2.Call
-keep,allowobfuscation,allowshrinking class retrofit2.Response
-keep,allowobfuscation,allowshrinking class kotlin.coroutines.Continuation
```

Symptoms without them: `Class cannot be cast to ParameterizedType`,
`Unable to create call adapter`, `Response must include generic type`.

### Moshi and kotlinx.serialization

- Moshi with codegen (`@JsonClass(generateAdapter = true)`) ships its own rules;
  reflection-based Moshi needs the model classes kept like Gson.
- kotlinx.serialization ships its rules; keep the library current, and keep a
  class's named companion object if it has one.

## Classes and members used by name

- `Class.forName("com.tokomaju.pos.payment.QrisPaymentProvider")`, class names in
  JSON, settings or XML that isn't a layout or the manifest:
  `-keep class com.tokomaju.pos.payment.QrisPaymentProvider { <init>(...); }`
- A method called by reflection: `-keepclassmembers class X { *** methodName(...); }`
- `@androidx.annotation.Keep` on the class or member does the same without a rule.
- JNI: methods called from native code by name need keeping too.

## Readable crash reports

- `-keepattributes SourceFile,LineNumberTable` keeps line numbers;
  `-renamesourcefileattribute SourceFile` hides the file names.
- Retrace with the mapping of the exact build:
  `retrace app/build/outputs/mapping/release/mapping.txt crash.txt`
  (`retrace` is in the Android SDK command-line tools).
- An app bundle (.aab) carries its mapping file to Play Console by itself; for an
  APK, upload `mapping.txt` in Play Console (App bundle explorer, Downloads) so
  Android vitals shows readable traces.

## Switches

| Setting | Effect |
|---|---|
| `android.enableR8.fullMode=false` | Compatibility mode: keeps more; a stopgap while adding rules |
| `-dontobfuscate` | Keeps names; useful to see whether a crash is renaming or removal |
| `-dontshrink` | Keeps everything; only for debugging |
| `-keep class ** { *; }` | Turns shrinking and obfuscation off in practice; release stays debug-sized |
