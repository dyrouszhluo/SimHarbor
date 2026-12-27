package dev.touchrig.diag

import android.app.Application
import android.os.Build
import android.os.Process
import android.util.Log
import dev.touchrig.diag.core.AppInfo
import dev.touchrig.diag.core.DiagLevel
import dev.touchrig.diag.core.ExitHistory
import dev.touchrig.diag.core.Ids
import dev.touchrig.diag.core.Launch
import dev.touchrig.diag.core.LogStore
import dev.touchrig.diag.core.Logger
import dev.touchrig.diag.core.Report
import dev.touchrig.diag.core.ReportStore
import dev.touchrig.diag.core.SerialWorker
import dev.touchrig.diag.core.Stacks
import org.acra.ACRA
import java.io.File

/**
 * @property captureCrashes install the Java/Kotlin fatal crash handler. Set to false if another crash SDK owns it.
 * @property captureExitReasons read native crashes and ANRs from the system on API 30+. This installs no handler.
 * @property inAppPackages packages whose frames are marked as app code. Defaults to the application id
 * and the package of the Application subclass.
 */
data class DiagConfig @JvmOverloads constructor(
    val captureCrashes: Boolean = true,
    val captureExitReasons: Boolean = true,
    val minLevel: DiagLevel = DiagLevel.DEBUG,
    val inAppPackages: List<String> = emptyList(),
)

/** Local logs and failure reports. Nothing is ever sent over the network. */
object DiagKit {
    private const val TAG = "TouchRigDiag"

    internal class Session(
        val launchId: String,
        val app: AppInfo,
        val inApp: List<String>,
        val worker: SerialWorker,
        val logger: Logger,
        val reports: ReportStore,
    ) {
        /** Only touched on the worker thread. */
        val recent = HashMap<String, Long>()
    }

    @Volatile
    internal var session: Session? = null
        private set

    internal fun root(filesDir: File) = File(filesDir, "TouchRigDiag")

    /** Call once from Application.attachBaseContext (after super) or onCreate. Later calls do nothing. */
    @JvmStatic
    @JvmOverloads
    @Synchronized
    fun start(application: Application, config: DiagConfig = DiagConfig()) {
        if (session != null) return
        try {
            // The crash library's helper process must not open a launch of its own.
            if (ACRA.isACRASenderServiceProcess()) return
            val root = root(application.filesDir)
            val launchId = Ids.random()
            val app = appInfo(application)
            val prefixes = config.inAppPackages.ifEmpty { defaultPackages(application) }
            val worker = SerialWorker()
            val reports = ReportStore(root)
            val logger = Logger(LogStore(root, launchId), worker, launchId, config.minLevel)
            val startedAt = System.currentTimeMillis()
            worker.submit {
                {
                    val history = ExitHistory(root, reports)
                    history.record(Launch(Process.myPid(), launchId, startedAt, app.version, app.build, Build.VERSION.RELEASE))
                    if (config.captureExitReasons && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                        ExitReasons.collect(application, history, prefixes)
                    }
                }
            }
            session = Session(launchId, app, prefixes, worker, logger, reports)
            if (config.captureCrashes) CrashCapture.install(application)
        } catch (error: Exception) {
            Log.w(TAG, "Diagnostics did not start", error)
        }
    }

    @JvmStatic
    @JvmOverloads
    fun log(
        level: DiagLevel,
        module: String,
        message: String,
        fields: Map<String, Any?> = emptyMap(),
        traceId: String? = null,
    ) {
        session?.logger?.log(level, module, message, fields, traceId)
    }

    /** A user behaviour event. */
    @JvmStatic
    @JvmOverloads
    fun event(name: String, fields: Map<String, Any?> = emptyMap()) {
        session?.logger?.event(name, fields)
    }

    /** Records a non-fatal error. The same type at the same place is kept once per ten seconds. */
    @JvmStatic
    fun record(throwable: Throwable) {
        val current = session ?: return
        val capturedAt = System.currentTimeMillis()
        val thread = Thread.currentThread().name
        current.worker.submit(droppable = true) {
            {
                val cause = Stacks.rootCause(throwable)
                val key = cause.javaClass.name + cause.stackTrace.firstOrNull()
                val last = current.recent[key]
                if (last == null || capturedAt - last >= 10_000) {
                    if (current.recent.size >= 64) current.recent.clear()
                    current.recent[key] = capturedAt
                    current.reports.write(
                        Report.build(
                            id = Ids.random(), kind = "error", capturedAt = capturedAt, launchId = current.launchId,
                            app = current.app, os = Build.VERSION.RELEASE, deviceModel = Build.MODEL,
                            type = cause.javaClass.name, signal = null, reason = cause.message, thread = thread,
                            frames = Stacks.frames(cause, current.inApp),
                        ),
                    )
                }
            }
        }
    }

    /** Waits for queued work to reach disk. Returns false on timeout or before [start]. */
    @JvmStatic
    @JvmOverloads
    fun flush(timeoutMillis: Long = 1000): Boolean = session?.worker?.flush(timeoutMillis) ?: false

    @Suppress("DEPRECATION")
    private fun appInfo(application: Application): AppInfo {
        val info = try {
            application.packageManager.getPackageInfo(application.packageName, 0)
        } catch (_: Exception) {
            null
        }
        val build = info?.let {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) it.longVersionCode else it.versionCode.toLong()
        }
        return AppInfo(application.packageName, info?.versionName, build?.toString())
    }

    private fun defaultPackages(application: Application): List<String> {
        val own = application.javaClass.name.substringBeforeLast('.', "")
            .takeUnless { !it.contains('.') || it.startsWith("android.") }
        return listOfNotNull(application.packageName, own).distinct()
    }
}
