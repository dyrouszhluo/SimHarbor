# Readable line numbers in crash reports.
-keepattributes SourceFile,LineNumberTable
# ACRA creates these plugins reflectively through their no-argument constructors.
-keep class dev.touchrig.diag.DiagCrashCollector { <init>(); }
-keep class dev.touchrig.diag.DiagSenderFactory { <init>(); }
-keep class org.acra.collector.TimeCollector { <init>(); }
-keep class org.acra.collector.SimpleValuesCollector { <init>(); }
-keep class org.acra.startup.UnapprovedStartupProcessor { <init>(); }
# The Timber adapter is optional.
-dontwarn timber.log.**
