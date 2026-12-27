plugins {
    id("com.android.library")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.touchrig.diag"
    compileSdk = 35

    defaultConfig {
        minSdk = 26
        consumerProguardFiles("consumer-rules.pro")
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
    api(project(":diag-core"))
    // 5.12.0 is built with the same Kotlin 2.0 as this library. Newer releases require Kotlin 2.3+ in every consumer.
    implementation("ch.acra:acra-core:5.12.0") {
        // Its POM lists an annotation processor (which drags in Guava) as a runtime dependency.
        exclude(group = "com.google.auto.service", module = "auto-service")
    }
    compileOnly("com.jakewharton.timber:timber:5.0.1")
}
