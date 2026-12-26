# Android dependencies

The Cutleaf application code and original test footage are covered by the [project MIT license](../LICENSE). Cutleaf links the following Android runtime libraries under the [Apache License, Version 2.0](Apache-2.0.txt). This list is based on the Gradle `debugRuntimeClasspath` resolution for the sample APK.

- The Android Open Source Project and AndroidX contributors. [Media3](https://github.com/androidx/media) 1.8.0 includes ExoPlayer, Common, Container, Database, DataSource, Decoder, Effect, Extractor, Muxer and Transformer. [AndroidX](https://github.com/androidx/androidx) also supplies Core 1.8.0, Annotation 1.6.0, Annotation Experimental 1.3.1, Collection 1.2.0, Concurrent Futures 1.2.0, Lifecycle 2.3.1, Arch Core 2.1.0, VersionedParcelable 1.1.1 and ExifInterface 1.3.6.
- JetBrains and contributors. [Kotlin](https://github.com/JetBrains/kotlin) standard library 1.8.0 and [JetBrains annotations](https://github.com/JetBrains/java-annotations) 13.0.
- Google and contributors. [Guava](https://github.com/google/guava) 33.3.1-android and failureaccess 1.0.2.

The source archive references external build and test tools. It does not contain an Android SDK, Gradle distribution, Maven mirror or precompiled dependencies. JUnit 4.13.2 is used for tests. Run `gradle :app:dependencies --configuration debugRuntimeClasspath` from this directory to audit resolved versions in a new build.
