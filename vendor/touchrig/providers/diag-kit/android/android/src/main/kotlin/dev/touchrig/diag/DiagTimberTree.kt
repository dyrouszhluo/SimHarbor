package dev.touchrig.diag

import android.util.Log
import dev.touchrig.diag.core.DiagLevel
import timber.log.Timber

/** Optional: requires the app to depend on Timber. Use `Timber.plant(DiagTimberTree())`. */
class DiagTimberTree : Timber.Tree() {
    override fun log(priority: Int, tag: String?, message: String, t: Throwable?) {
        val level = when {
            priority >= Log.ERROR -> DiagLevel.ERROR
            priority == Log.WARN -> DiagLevel.WARNING
            priority == Log.INFO -> DiagLevel.INFO
            else -> DiagLevel.DEBUG
        }
        DiagKit.log(level, tag ?: "timber", message)
    }
}
