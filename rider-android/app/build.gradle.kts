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

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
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
