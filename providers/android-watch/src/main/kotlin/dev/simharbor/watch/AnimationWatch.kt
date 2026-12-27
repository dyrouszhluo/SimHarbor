package dev.simharbor.watch

import android.app.Activity
import android.app.Application
import android.content.pm.ApplicationInfo
import android.graphics.Matrix
import android.graphics.Rect
import android.graphics.RectF
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Choreographer
import android.view.View
import android.view.ViewTreeObserver
import dev.apploop.runtime.RuntimeKit
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.math.atan2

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
    private val refresh = Choreographer.getInstance()
    private val pulse = object : Choreographer.FrameCallback {
        override fun doFrame(frameTimeNanos: Long) {
            val recording = active ?: return
            if (frameTimeNanos >= recording.deadline) {
                finish("duration")
                return
            }
            // Date each observation with its frame clock. Work queued before
            // onPreDraw must not appear as changes in the animation's velocity.
            if (frameTimeNanos <= recording.lastRefresh) {
                refresh.postFrameCallback(this)
                return
            }
            recording.lastRefresh = frameTimeNanos
            if (recording.pending != null) recording.missed++
            recording.pending = frameTimeNanos
            // Request a traversal even for a resting endpoint. This observes the
            // UI thread, independent of hardware presentation or compositor timing.
            if (!root.isDirty) root.invalidate()
            refresh.postFrameCallback(this)
        }
    }
    private val timeout = Runnable { finish("duration") }
    private val registered = mutableMapOf<String, Target>()
    private val lateTargets = mutableSetOf<String>()
    private val matrix = Matrix()
    private val rect = RectF()
    private val bounds = Rect()
    private val clip = RectF()
    private val selection = RectF()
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

    /**
     * Some views advance their offset during drawing. If any of these targets
     * is present, read the entire recording after traversal on the UI thread.
     * A superseded refresh is missed, never shifted to another clock tick.
     */
    fun afterTraversalFor(vararg names: String) {
        require(active == null && names.all { NAME.matches(it) })
        lateTargets.addAll(names)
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
                val region = input.optJSONArray("region")?.let { a ->
                    List(a.length()) { (a.opt(it) as? Number)?.toDouble() ?: Double.NaN }
                }
                when {
                    active != null || last?.stream?.done == false -> error("WATCH_ACTIVE")
                    input.has("region") && (region == null || !validRegion(region)) -> error("WATCH_QUERY_INVALID")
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
                            val afterTraversal = names.any { it in lateTargets }
                            val stream = WatchStream(fileFor(id), id, names, region, afterTraversal) { completed ->
                                main.post { if (active?.stream === completed) finish("limit") }
                            }
                            active = Recording(id, targets, region, stream, duration)
                            stream.start()
                            refresh.postFrameCallback(pulse)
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
                recording.stream.failed -> error("WATCH_IO")
                recording !== active && recording.stream.samples == 0 -> error("WATCH_UNAVAILABLE")
                else -> response.put("state", if (recording === active) "recording" else "finished")
                    .put("samples", if (recording.stream.done) recording.stream.written else recording.stream.samples)
                    .put("targets", JSONArray(recording.targets.keys))
            }
        }
        writeAtomic(File(directory, "simharbor-watch-response.json"), response.toString())
    }

    private fun mapToWindow(view: View, local: RectF) {
        matrix.reset()
        view.transformMatrixToGlobal(matrix)
        matrix.mapRect(local)
        local.offset((window[0] - screen[0]).toFloat(), (window[1] - screen[1]).toFloat())
    }

    private fun measure(target: Target, view: View): FloatArray? {
        if (!view.isAttachedToWindow || !view.isLaidOut || view.rootView !== root) return null
        // getGlobalVisibleRect applies ancestor clipChildren / clipToPadding in root coordinates.
        if (!view.getGlobalVisibleRect(bounds) || bounds.isEmpty) return null
        clip.set(bounds)
        clip.offset(window[0].toFloat(), window[1].toFloat())
        if (!clip.intersect(selection)) return null
        var alpha = 1f
        var parent: View? = view
        while (parent != null) {
            if (parent.visibility != View.VISIBLE) return null
            alpha *= parent.alpha
            if (!(alpha > 0f)) return null
            if (parent.getClipBounds(bounds)) {
                if (bounds.isEmpty) return null
                rect.set(bounds)
                mapToWindow(parent, rect)
                if (rect.isEmpty || !clip.intersect(rect)) return null
            }
            parent = parent.parent as? View
        }
        rect.set(0f, 0f, view.width.toFloat(), view.height.toFloat())
        target.localBounds?.invoke(view, rect)
        if (rect.isEmpty) return null
        mapToWindow(view, rect)
        // Clip only for membership. Preserve the complete transformed geometry.
        if (rect.isEmpty || !RectF.intersects(rect, clip)) return null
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
        val timestamp = recording.pending ?: return true
        if (recording.stream.afterTraversal) {
            main.post {
                if (active === recording && recording.pending == timestamp) sample(recording, timestamp)
            }
        } else {
            sample(recording, timestamp)
        }
        return true
    }

    private fun sample(recording: Recording, timestamp: Long) {
        recording.pending = null
        if (System.nanoTime() >= recording.deadline) {
            finish("duration")
            return
        }
        val frame = Snapshot(timestamp + recording.elapsedOffset, recording.targets.size, recording.missed)
        recording.missed = 0
        root.getLocationOnScreen(screen)
        root.getLocationInWindow(window)
        val left = window[0].toFloat()
        val top = window[1].toFloat()
        selection.set(left, top, left + root.width, top + root.height)
        recording.region?.let { r ->
            selection.set(left + (root.width * r[0]).toFloat(), top + (root.height * r[1]).toFloat(),
                left + (root.width * (r[0] + r[2])).toFloat(), top + (root.height * (r[1] + r[3])).toFloat())
        }
        if (root.windowVisibility == View.VISIBLE && !selection.isEmpty) {
            for ((index, target) in recording.targets.values.withIndex()) {
                try {
                    val view = target.view() ?: continue
                    val value = measure(target, view) ?: continue
                    frame.nodes[index] = value
                    frame.goals[index] = target.goal?.invoke(view, value.copyOf())?.takeIf { it.size == 6 }?.copyOf()
                } catch (_: RuntimeException) {
                    // An unavailable view or goal affects only this target.
                }
            }
        }
        if (!recording.stream.offer(frame)) finish("limit")
    }

    private fun fileFor(id: String) = File(directory, "simharbor-watch-$id.json")

    private fun finish(reason: String) {
        val recording = active ?: return
        active = null
        last = recording
        main.removeCallbacks(timeout)
        root.viewTreeObserver.takeIf { it.isAlive }?.removeOnPreDrawListener(this)
        refresh.removeFrameCallback(pulse)
        recording.stream.finish(reason)
        onStop()
    }

    override fun close() {
        if (closed) return
        closed = true
        finish("background")
        activity.unregisterActivityLifecycleCallbacks(this)
    }

    override fun onActivityStopped(activity: Activity) = finish("background")
    override fun onActivityDestroyed(activity: Activity) = close()
    override fun onActivityCreated(activity: Activity, state: Bundle?) = Unit
    override fun onActivityStarted(activity: Activity) = Unit
    override fun onActivityResumed(activity: Activity) = Unit
    override fun onActivityPaused(activity: Activity) = Unit
    override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) = Unit

    private class Recording(
        val id: String,
        val targets: Map<String, Target>,
        val region: List<Double>?,
        val stream: WatchStream,
        durationMs: Int,
    ) {
        // Convert the monotonic Choreographer clock to screenrecord's elapsed
        // time once. Going to the background ends this recording.
        val elapsedOffset = SystemClock.elapsedRealtimeNanos() - System.nanoTime()
        val deadline = System.nanoTime() + durationMs * 1_000_000L
        var lastRefresh = Long.MIN_VALUE
        var pending: Long? = null
        var missed = 0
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
