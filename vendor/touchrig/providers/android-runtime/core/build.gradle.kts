plugins {
    id("org.jetbrains.kotlin.jvm")
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    jvmToolchain(17)
}

tasks.register<JavaExec>("runRuntimeKitTests") {
    group = "verification"
    description = "Runs standalone RuntimeKit JVM tests using check() without JUnit."
    classpath = sourceSets["test"].runtimeClasspath
    mainClass.set("dev.apploop.runtime.RuntimeKitTestMainKt")
}

// The OkHttp wrapper lives in the Android module but needs no Android, so it is tested here against real
// OkHttp. -PokhttpRuntime=<version> runs it on another release than the one it is compiled against.
val okhttpTest = sourceSets.create("okhttpTest") {
    kotlin.srcDir("src/okhttpTest/kotlin")
    kotlin.srcDir("../android/src/main/kotlin")
    kotlin.include("**/OkHttpCapture*.kt")
    compileClasspath += sourceSets["main"].output
}

dependencies {
    "okhttpTestImplementation"("com.squareup.okhttp3:okhttp:4.12.0")
}

tasks.register<JavaExec>("runOkHttpCaptureTests") {
    group = "verification"
    description = "Runs the OkHttp interceptor against a loopback server."
    val other = providers.gradleProperty("okhttpRuntime").orNull
    val libraries = if (other == null) okhttpTest.runtimeClasspath else
        configurations.detachedConfiguration(dependencies.create("com.squareup.okhttp3:okhttp:$other")) +
            okhttpTest.output + sourceSets["main"].runtimeClasspath
    classpath = libraries + sourceSets["main"].output
    mainClass.set("dev.apploop.runtime.android.OkHttpCaptureTestKt")
}
