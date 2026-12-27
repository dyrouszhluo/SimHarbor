package dev.touchrig.diag

import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.content.Context
import android.os.Build
import androidx.annotation.RequiresApi
import dev.touchrig.diag.core.ExitHistory
import dev.touchrig.diag.core.ExitKind
import dev.touchrig.diag.core.ProcessExit

@RequiresApi(Build.VERSION_CODES.R)
internal object ExitReasons {
    private const val TRACE_LIMIT = 2 * 1024 * 1024

    fun collect(context: Context, history: ExitHistory, inApp: List<String>) {
        val manager = context.getSystemService(ActivityManager::class.java) ?: return
        val exits = manager.getHistoricalProcessExitReasons(null, 0, 32).mapNotNull { info ->
            // REASON_CRASH is left to the in-process handler, which has the throwable.
            val kind = when (info.reason) {
                ApplicationExitInfo.REASON_ANR -> ExitKind.ANR
                ApplicationExitInfo.REASON_CRASH_NATIVE -> ExitKind.NATIVE_CRASH
                else -> return@mapNotNull null
            }
            ProcessExit(info.pid, info.timestamp, kind, info.status, info.description) {
                // For native crashes the stream is a binary tombstone, so only ANRs call this.
                info.traceInputStream?.use { stream ->
                    val buffer = ByteArray(TRACE_LIMIT)
                    var size = 0
                    while (size < buffer.size) {
                        val read = stream.read(buffer, size, buffer.size - size)
                        if (read < 0) break
                        size += read
                    }
                    String(buffer, 0, size)
                }
            }
        }
        history.process(exits, context.packageName, Build.MODEL, inApp)
    }
}
