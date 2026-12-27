package dev.touchrig.diag

import android.app.Application
import android.content.Context
import android.os.Build
import android.util.Log
import dev.touchrig.diag.core.Ids
import dev.touchrig.diag.core.Json
import dev.touchrig.diag.core.Report
import dev.touchrig.diag.core.ReportStore
import dev.touchrig.diag.core.Stacks
import org.acra.ACRA
import org.acra.ReportField
import org.acra.builder.ReportBuilder
import org.acra.collector.Collector
import org.acra.collector.SimpleValuesCollector
import org.acra.collector.TimeCollector
import org.acra.config.CoreConfiguration
import org.acra.config.CoreConfigurationBuilder
import org.acra.data.CrashReportData
import org.acra.plugins.SimplePluginLoader
import org.acra.sender.ReportSender
import org.acra.sender.ReportSenderException
import org.acra.sender.ReportSenderFactory
import org.acra.startup.UnapprovedStartupProcessor

private const val KEY = "TOUCHRIG_REPORT"

internal object CrashCapture {
    fun install(application: Application) {
        if (ACRA.isInitialised) {
            Log.w("TouchRigDiag", "ACRA is already set up by the app; Java crashes are not recorded locally")
            return
        }
        val configuration = CoreConfigurationBuilder()
            .withSharedPreferencesName("touchrig_diag_acra")
            // Only what ACRA needs to name its own file; no logcat, identifiers or preferences.
            .withReportContent(listOf(ReportField.REPORT_ID, ReportField.USER_CRASH_DATE, ReportField.IS_SILENT))
            .withPluginLoader(
                SimplePluginLoader(
                    TimeCollector::class.java,
                    SimpleValuesCollector::class.java,
                    DiagCrashCollector::class.java,
                    DiagSenderFactory::class.java,
                    UnapprovedStartupProcessor::class.java,
                ),
            )
            .withAlsoReportToAndroidFramework(true)
            .withSendReportsInDevMode(true)
            .build()
        ACRA.init(application, configuration)
    }
}

/** Runs in the crashing process while the throwable is still alive. */
internal class DiagCrashCollector : Collector {
    override val order: Collector.Order
        get() = Collector.Order.FIRST

    override fun collect(
        context: Context,
        config: CoreConfiguration,
        reportBuilder: ReportBuilder,
        crashReportData: CrashReportData,
    ) {
        val session = DiagKit.session ?: return
        val throwable = reportBuilder.exception ?: return
        val cause = Stacks.rootCause(throwable)
        val report = Report.build(
            id = Ids.random(), kind = "crash", capturedAt = System.currentTimeMillis(), launchId = session.launchId,
            app = session.app, os = Build.VERSION.RELEASE, deviceModel = Build.MODEL,
            type = cause.javaClass.name, signal = null, reason = cause.message,
            thread = reportBuilder.uncaughtExceptionThread?.name,
            frames = Stacks.frames(cause, session.inApp),
        )
        crashReportData.put(KEY, Json.write(report))
        session.worker.flush(500)
    }
}

internal class DiagSenderFactory : ReportSenderFactory {
    override fun create(context: Context, config: CoreConfiguration): ReportSender = DiagSender()
}

/**
 * A "foreground" sender is run by ACRA synchronously in the crashing process, before it dies.
 * If writing fails, ACRA keeps its own copy and calls this again on a later start.
 */
internal class DiagSender : ReportSender {
    override fun requiresForeground(): Boolean = true

    override fun send(context: Context, errorContent: CrashReportData) {
        val text = errorContent[KEY] as? String ?: return
        val report = Json.parseObject(text) ?: return
        if (!ReportStore(DiagKit.root(context.filesDir)).write(report)) {
            throw ReportSenderException("Could not write the local report")
        }
    }
}
