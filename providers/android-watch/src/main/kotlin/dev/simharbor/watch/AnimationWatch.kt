package dev.simharbor.watch

import android.app.Activity
import android.app.Application
import android.content.pm.ApplicationInfo
import android.graphics.Matrix
import android.graphics.RectF
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.view.ViewTreeObserver
import dev.apploop.runtime.RuntimeKit
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors
import kotlin.math.atan2
import kotlin.math.round

/**
 * Debug-only, API 29+. Create on the main thread before starting the RuntimeKit bridge.
 * A target is an app resource entry name or an explicit [register] alias. No traversal
 * of text, accessibility labels, pixels or child properties is performed.
 */
class AnimationWatch(
    private val activity: Activity,
    runtime: RuntimeKit,
    private val defaults: List<String>,
    private val onStart: (List<String>) -> Unit = {},
    private val onStop: () -> Unit = {},
) : AutoCloseable, ViewTreeObserver.OnPreDrawListener, Application.ActivityLifecycleCallbacks {
    private val root = activity.window.decorView
    private val directory = activity.filesDir
    private val main = Handler(Looper.getMainLooper())
    private val writer = Executors.newSingleThreadExecutor()
    private val timeout = Runnable { finish("duration") }
    private val registered = mutableMapOf<String, Target>()
    private val matrix = Matrix()
    private val rect = RectF()
    private val axis = FloatArray(2)
    private val screen = IntArray(2)
    private val window = IntArray(2)
    private var active: Recording? = null
    private var last: Recording? = null
    private var closed = false

    init {
        check(Looper.myLooper() == Looper.getMainLooper())
        check(activity.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0)
        require(validTargets(defaults))
        runtime.registerAction("animationWatch") { command() }
        activity.registerActivityLifecycleCallbacks(this)
    }

    private class Target(
        val view: () -> View?,
        val localBounds: ((View, RectF) -> Unit)? = null,
        val goal: ((View, FloatArray) -> FloatArray?)? = null,
    )

    /**
     * Optional localBounds selects a Canvas region in local px. goal may return an independently
     * known endpoint [centerX, centerY, width, height, alpha, rotation] in window dp and degrees.
     * Leave it null for arbitrary Views where Android does not expose a target value.
     */
    fun register(
        name: String,
        view: () -> View?,
        localBounds: ((View, RectF) -> Unit)? = null,
        goal: ((View, FloatArray) -> FloatArray?)? = null,
    ) {
        require(NAME.matches(name) && name !in registered)
        registered[name] = Target(view, localBounds, goal)
    }

    private fun resolve(name: String): Target? {
        registered[name]?.let { return it }
        val id = activity.resources.getIdentifier(name, "id", activity.packageName)
        if (id == 0) return null
        return Target({ root.findViewById<View>(id) })
    }

    private fun command() {
        val request = File(directory, "simharbor-watch-request.json")
        if (closed || !request.isFile || request.length() !in 1..8192L) return
        val input = JSONObject(request.readText())
        val token = input.getString("token")
        val id = input.getString("recordingId")
        require(HEX.matches(token) && HEX.matches(id))
        val response = JSONObject().put("token", token).put("recordingId", id)
        fun error(code: String) {
            response.put("state", "error").put("error", code).put("samples", 0)
        }
        val operation = input.getString("operation")
        when (operation) {
            "start" -> {
                val array = input.getJSONArray("targets")
                val names = List(array.length()) { array.getString(it) }.ifEmpty { defaults }
                val duration = input.getInt("durationMs")
                when {
                    active != null -> error("WATCH_ACTIVE")
                    !validTargets(names) || duration !in 100..15000 -> error("WATCH_QUERY_INVALID")
                    !root.isAttachedToWindow || root.windowVisibility != View.VISIBLE ->
                        error("WATCH_UNAVAILABLE")
                    last?.id == id || fileFor(id).exists() -> error("WATCH_ID_REUSED")
                    else -> {
                        val targets = names.mapNotNull { name -> resolve(name)?.let { name to it } }.toMap()
                        if (targets.size != names.size) {
                            error("WATCH_TARGET_NOT_FOUND")
                        } else {
                            onStart(names)
                            active = Recording(id, targets)
                            root.viewTreeObserver.addOnPreDrawListener(this)
                            root.invalidate()
                            main.postDelayed(timeout, duration.toLong())
                        }
                    }
                }
            }
            "stop" -> if (active?.id == id) finish("stopped")
            "status" -> Unit
            else -> error("WATCH_QUERY_INVALID")
        }
        if (!response.has("error")) {
            val recording = active?.takeIf { it.id == id } ?: last?.takeIf { it.id == id }
            when {
                recording == null -> error("WATCH_NOT_FOUND")
                recording.failed -> error("WATCH_IO")
                else -> response.put("state", if (recording === active) "recording" else "finished")
                    .put("samples", recording.frames.size).put("targets", JSONArray(recording.targets.keys))
            }
        }
        writeAtomic(File(directory, "simharbor-watch-response.json"), response.toString())
    }

    private fun measure(target: Target, view: View): FloatArray? {
        if (!view.isAttachedToWindow || !view.isLaidOut || view.rootView !== root) return null
        var alpha = 1f
        var parent: View? = view
        while (parent != null) {
            if (parent.visibility != View.VISIBLE) return null
            alpha *= parent.alpha
            parent = parent.parent as? View
        }
        rect.set(0f, 0f, view.width.toFloat(), view.height.toFloat())
        target.localBounds?.invoke(view, rect)
        matrix.reset()
        view.transformMatrixToGlobal(matrix)
        matrix.mapRect(rect)
        rect.offset((window[0] - screen[0]).toFloat(), (window[1] - screen[1]).toFloat())
        axis[0] = 1f
        axis[1] = 0f
        matrix.mapVectors(axis)
        val rotation = Math.toDegrees(atan2(axis[1], axis[0]).toDouble()).toFloat()
        val dp = view.resources.displayMetrics.density
        return floatArrayOf(rect.centerX() / dp, rect.centerY() / dp, rect.width() / dp, rect.height() / dp,
            alpha.coerceIn(0f, 1f), rotation)
    }

    override fun onPreDraw(): Boolean {
        val recording = active ?: return true
        // Match screenrecord's Winscope elapsed time, including any device sleep.
        val now = SystemClock.elapsedRealtimeNanos()
        if (recording.frames.isEmpty()) recording.started = now
        val frame = Frame((now - recording.started) / 1e6)
        root.getLocationOnScreen(screen)
        root.getLocationInWindow(window)
        for ((name, target) in recording.targets) {
            try {
                val view = target.view() ?: continue
                val value = measure(target, view) ?: continue
                if (value.any { !it.isFinite() }) continue
                frame.nodes[name] = value
                val goal = target.goal?.invoke(view, value.copyOf()) ?: continue
                if (goal.size == 6 && goal.all { it.isFinite() }) frame.goals[name] = goal.copyOf()
            } catch (_: RuntimeException) {
                // A broken app callback leaves a gap in this target's evidence only.
                frame.nodes.remove(name)
            }
        }
        recording.frames.add(frame)
        if (recording.frames.size >= 2000) {
            finish("limit")
        } else {
            // A resting sample after motion is required for endpoint checks. This forces
            // redraws while recording, so never interpret this clock as actual presentation.
            root.postInvalidateOnAnimation()
        }
        return true
    }

    private fun fileFor(id: String) = File(directory, "simharbor-watch-$id.json")

    private fun finish(reason: String) {
        val recording = active ?: return
        active = null
        last = recording
        main.removeCallbacks(timeout)
        root.viewTreeObserver.takeIf { it.isAlive }?.removeOnPreDrawListener(this)
        onStop()
        val file = fileFor(recording.id)
        writer.execute {
            try {
                writeAtomic(file, recording.encode(reason))
            } catch (_: Exception) {
                recording.failed = true
            }
        }
    }

    override fun close() {
        if (closed) return
        closed = true
        finish("background")
        activity.unregisterActivityLifecycleCallbacks(this)
        writer.shutdown()
    }

    override fun onActivityStopped(activity: Activity) = finish("background")
    override fun onActivityDestroyed(activity: Activity) = close()
    override fun onActivityCreated(activity: Activity, state: Bundle?) = Unit
    override fun onActivityStarted(activity: Activity) = Unit
    override fun onActivityResumed(activity: Activity) = Unit
    override fun onActivityPaused(activity: Activity) = Unit
    override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) = Unit

    private class Frame(val t: Double) {
        val nodes = linkedMapOf<String, FloatArray>()
        val goals = linkedMapOf<String, FloatArray>()

        private fun geometry(values: Map<String, FloatArray>): JSONObject {
            val obj = JSONObject()
            for ((name, channels) in values) {
                val row = JSONArray()
                for (v in channels) row.put(round(v * 1000.0) / 1000.0)
                obj.put(name, row)
            }
            return obj
        }

        fun encode(): String {
            val obj = JSONObject().put("t", t).put("nodes", geometry(nodes))
            if (goals.isNotEmpty()) obj.put("goals", geometry(goals))
            return obj.toString()
        }
    }

    private class Recording(val id: String, val targets: Map<String, Target>) {
        var started = 0L
        val frames = ArrayList<Frame>()
        @Volatile var failed = false

        fun encode(reason: String): String {
            val data = StringBuilder("{\"version\":1,\"recordingId\":\"$id\",\"targets\":")
            data.append(JSONArray(targets.keys))
            if (frames.isNotEmpty()) data.append(",\"startUptimeMs\":").append(started / 1e6)
            data.append(",\"frames\":[")
            var end = reason
            for ((i, frame) in frames.withIndex()) {
                val row = frame.encode()
                // Names and data are ASCII. Reserve space for the comma and final fields.
                if (data.length + row.length + 64 > 2 * 1024 * 1024) {
                    end = "limit"
                    break
                }
                if (i > 0) data.append(',')
                data.append(row)
            }
            return data.append("],\"reason\":\"$end\"}").toString()
        }
    }

    private companion object {
        val NAME = Regex("[A-Za-z][A-Za-z0-9_.-]{0,63}")
        val HEX = Regex("[a-f0-9]{32}")
        fun validTargets(names: List<String>) =
            names.size in 1..8 && names.distinct().size == names.size && names.all(NAME::matches)

        fun writeAtomic(target: File, data: String) {
            val temp = File.createTempFile("watch-", ".tmp", target.parentFile)
            try {
                temp.writeText(data)
                check(temp.renameTo(target))
            } finally {
                temp.delete()
            }
        }
    }
}
