plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.tokomaju.harga"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.tokomaju.harga"
        minSdk = 23
        targetSdk = 30
        versionCode = 7
        versionName = "1.2"
    }
}
