package dev.touchrig.diaglab

import android.app.Activity
import android.app.Application
import android.os.Bundle
import android.widget.Button
import android.widget.LinearLayout
import dev.touchrig.diag.DiagKit
import dev.touchrig.diag.core.DiagLevel

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        DiagKit.start(this)
        DiagKit.log(DiagLevel.INFO, "lab", "launched")
    }
}

class MainActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val column = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 240, 48, 48)
        }
        fun button(viewId: Int, title: String, action: () -> Unit) = column.addView(
            Button(this).apply {
                id = viewId
                text = title
                setOnClickListener { action() }
            },
        )
        button(R.id.log, "Log") {
            DiagKit.log(DiagLevel.INFO, "lab", "log button", mapOf("token" to "abc", "n" to 1))
            DiagKit.event("tap_log")
        }
        button(R.id.crash, "Crash") {
            DiagKit.log(DiagLevel.INFO, "lab", "crash button")
            crashNow(null)
        }
        button(R.id.anr, "ANR") {
            DiagKit.log(DiagLevel.INFO, "lab", "anr button")
            Thread.sleep(60_000)
        }
        button(R.id.nonfatal, "Non-fatal") {
            DiagKit.record(IllegalStateException("expected"))
        }
        setContentView(column)
    }
}
