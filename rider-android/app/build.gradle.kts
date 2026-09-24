plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "org.nokvo.dine.rider"
    compileSdk = 35

    defaultConfig {
        applicationId = "org.nokvo.dine.rider"
        // ⚠️ 26, NOT LOWER. Notification channels are required from 26 and the
        // foreground service this app exists for cannot show its notification
        // without one. A rider on Android 7 falls back to the web page.
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"

        // Where the rider page lives. A build-time constant rather than a
        // setting, because an app pointed at the wrong host is not a
        // misconfiguration — it is a different app.
        buildConfigField("String", "NOKVO_BASE_URL", "\"https://dine.nokvo.org\"")
        buildConfigField("String", "NOKVO_HOST", "\"dine.nokvo.org\"")
    }

    buildFeatures {
        buildConfig = true
    }

    // ⚠️ A STABLE KEY, AND THE REASON IS NOT CEREMONY. With no signingConfig
    // at all, AGP falls back to `~/.android/debug.keystore` — which a fresh CI
    // runner GENERATES PER RUN. Three consequences, all of which make a pilot
    // impossible: the fingerprint changes every build so `assetlinks.json`
    // cannot be pinned to it, an App Link therefore never verifies, and build
    // N+1 refuses to install over build N with "signatures do not match".
    //
    // The keystore arrives base64 in an environment variable rather than living
    // in the repository, for the obvious reason. Absent, the build falls back
    // to debug signing so that somebody without the secrets can still compile.
    signingConfigs {
        create("release") {
            val store = System.getenv("ANDROID_KEYSTORE_PATH")
            if (!store.isNullOrBlank() && file(store).exists()) {
                storeFile = file(store)
                storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("ANDROID_KEY_ALIAS")
                keyPassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
                storeType = "PKCS12"
            }
        }
    }

    buildTypes {
        release {
            // ⚠️ MINIFY STAYS OFF. `Bridge` is reached by name from JavaScript
            // and `TrackingService` by name from the manifest; a shrinker that
            // gets either wrong produces an APK that installs, launches, and
            // silently never tracks — the exact failure this whole app exists
            // to end, reintroduced by a build flag.
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            val store = System.getenv("ANDROID_KEYSTORE_PATH")
            signingConfig = if (!store.isNullOrBlank() && file(store).exists()) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    // Fused location rather than LocationManager: it merges GPS, wifi and cell,
    // and it is what every other delivery app on the rider's phone is already
    // using — so the battery cost is the one they are used to.
    implementation("com.google.android.gms:play-services-location:21.3.0")
}
