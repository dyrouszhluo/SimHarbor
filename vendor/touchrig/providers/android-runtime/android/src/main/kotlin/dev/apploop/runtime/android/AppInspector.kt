package dev.apploop.runtime.android

import android.Manifest
import android.app.Activity
import android.app.Application
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Point
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.Bundle
import android.os.Debug
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.system.Os
import android.system.OsConstants
import android.view.Display
import android.view.View
import android.view.inspector.WindowInspector
import dev.apploop.runtime.InspectError
import dev.apploop.runtime.InspectFiles
import dev.apploop.runtime.InspectHandler
import dev.apploop.runtime.InspectQuery
import dev.apploop.runtime.NetworkLog
import dev.apploop.runtime.ProcStat
import dev.apploop.runtime.PushLog
import dev.apploop.runtime.Redaction
import java.io.File
import java.lang.ref.WeakReference

private const val SCREEN_VIEW_COST = 280_000

/** Live activities in creation order, kept for the whole process. Main thread only. */
internal object ActivityTracker : Application.ActivityLifecycleCallbacks {
    private val live = ArrayList<WeakReference<Activity>>()
    private var resumedActivity = WeakReference<Activity>(null)
    private var registered = false

    val activities: List<Activity> get() = live.mapNotNull { it.get() }.filterNot { it.isDestroyed }
    val resumed: Activity? get() = resumedActivity.get()?.takeUnless { it.isDestroyed }

    fun start(context: Context) {
        if (!registered) {
            (context.applicationContext as? Application)?.let {
                it.registerActivityLifecycleCallbacks(this)
                registered = true
            }
        }
        // The starting Activity may already be past its callbacks.
        ViewTreeCapture.activityOf(context)?.let {
            add(it)
            if (it.hasWindowFocus()) resumedActivity = WeakReference(it)
        }
    }

    private fun add(activity: Activity) {
        if (live.none { it.get() === activity }) live.add(WeakReference(activity))
    }

    override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) = add(activity)
    override fun onActivityStarted(activity: Activity) = add(activity)

    override fun onActivityResumed(activity: Activity) {
        add(activity)
        resumedActivity = WeakReference(activity)
    }

    override fun onActivityPaused(activity: Activity) {
        if (resumedActivity.get() === activity) resumedActivity = WeakReference(null)
    }

    override fun onActivityStopped(activity: Activity) = Unit
    override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) = Unit

    override fun onActivityDestroyed(activity: Activity) {
        live.removeAll { it.get() == null || it.get() === activity }
    }
}

/** Reads the app's own state for `inspect`. Only [screen] runs on the main thread. */
internal class AppInspector(private val context: Context, private val views: ViewTreeCapture) : InspectHandler {
    private val main = Handler(Looper.getMainLooper())
    private val files = InspectFiles(context.dataDir)
    private val database = InspectDatabase(files)

    override fun inspect(query: InspectQuery, respond: (Result<Map<String, Any?>>) -> Unit) {
        if (query is InspectQuery.Screen) {
            main.post { respond(runCatching { screen(query.views) }) }
        } else {
            respond(runCatching { read(query) })
        }
    }

    private fun read(query: InspectQuery): Map<String, Any?> = when (query) {
        InspectQuery.Process -> process()
        InspectQuery.Storage -> storage()
        is InspectQuery.Preference -> preference(query.key)
        is InspectQuery.FilePart -> files.read(query.path, query.offset, query.limit)
        InspectQuery.Databases -> database.list()
        is InspectQuery.Tables -> database.tables(query.path)
        is InspectQuery.Sql -> database.query(query.path, query.sql, query.limit)
        is InspectQuery.Requests -> NetworkLog.shared.list(query.after, query.limit)
        is InspectQuery.RequestDetail -> NetworkLog.shared.detail(query.seq)
        InspectQuery.Push -> push()
        is InspectQuery.Screen -> throw InspectError.failed()
    }

    // process

    private class Task(val id: String, val stat: ProcStat)

    private fun stat(path: String): ProcStat? = try {
        ProcStat.parse(File(path).readText())
    } catch (_: java.io.IOException) {
        null
    }

    private fun threads(): List<Task> = File("/proc/self/task").list().orEmpty().mapNotNull { id ->
        stat("/proc/self/task/$id/stat")?.let { Task(id, it) }
    }

    private fun process(): Map<String, Any?> {
        val hz = Os.sysconf(OsConstants._SC_CLK_TCK).takeIf { it > 0 } ?: throw InspectError.failed()
        val started = SystemClock.elapsedRealtimeNanos()
        val before = threads().associate { it.id to it.stat.userTicks + it.stat.systemTicks }
        SystemClock.sleep(200)
        val after = threads()
        val seconds = (SystemClock.elapsedRealtimeNanos() - started) / 1e9
        val total = stat("/proc/self/stat") ?: throw InspectError.failed()
        fun round(value: Double) = Math.round(value * 10) / 10.0
        val usage = after.map {
            // A thread that began inside the window spent all of its time there.
            val ticks = it.stat.userTicks + it.stat.systemTicks - (before[it.id] ?: 0)
            val name = if (it.id == Process.myPid().toString()) "main" else it.stat.name
            name to maxOf(0L, ticks) * 100.0 / hz / seconds
        }
        val memory = Debug.MemoryInfo().also(Debug::getMemoryInfo)
        val resident = File("/proc/self/status").useLines { lines ->
            lines.firstOrNull { it.startsWith("VmRSS:") }?.filter(Char::isDigit)?.toLongOrNull()
        }
        val runtime = Runtime.getRuntime()
        val power = context.getSystemService(PowerManager::class.java)
        val thermal = if (Build.VERSION.SDK_INT >= 29 && power != null) {
            when (power.currentThermalStatus) {
                PowerManager.THERMAL_STATUS_NONE -> "nominal"
                PowerManager.THERMAL_STATUS_LIGHT, PowerManager.THERMAL_STATUS_MODERATE -> "fair"
                PowerManager.THERMAL_STATUS_SEVERE -> "serious"
                else -> "critical"
            }
        } else {
            null
        }
        return mapOf(
            "uptimeMs" to SystemClock.elapsedRealtime() - Process.getStartElapsedRealtime(),
            "memory" to mapOf(
                "footprintBytes" to memory.totalPss * 1024L, "peakFootprintBytes" to null,
                "residentBytes" to resident?.times(1024),
                "javaHeapBytes" to runtime.totalMemory() - runtime.freeMemory(),
                "nativeHeapBytes" to Debug.getNativeHeapAllocatedSize(),
            ),
            "cpu" to mapOf(
                "percent" to round(usage.sumOf { it.second }),
                "userMs" to total.userTicks * 1000 / hz, "systemMs" to total.systemTicks * 1000 / hz,
                "threadCount" to after.size,
                "threads" to usage.sortedByDescending { it.second }.take(10).map {
                    mapOf("name" to it.first, "percent" to round(it.second))
                },
            ),
            "thermal" to thermal,
            "lowPower" to power?.isPowerSaveMode,
        )
    }

    // storage

    private fun preferenceFiles(): List<String> = File(context.dataDir, "shared_prefs").list().orEmpty()
        .filter { it.endsWith(".xml") }.map { it.removeSuffix(".xml") }.sorted()

    private fun typeName(value: Any?) = when (value) {
        is Boolean -> "bool"
        is Int -> "int"
        is Long -> "long"
        is Float -> "float"
        is String -> "string"
        else -> "set"
    }

    private fun size(value: Any?): Int = when (value) {
        is Boolean -> 1
        is Int, is Float -> 4
        is Long -> 8
        is String -> value.toByteArray().size
        is Set<*> -> value.sumOf { size(it) }
        else -> 0
    }

    private fun storage(): Map<String, Any?> {
        val defaults = ArrayList<Map<String, Any?>>()
        var cut = false
        for (file in preferenceFiles()) {
            val values = context.getSharedPreferences(file, Context.MODE_PRIVATE).all
            for (key in values.keys.sorted()) {
                if (defaults.size == 500) {
                    cut = true
                    break
                }
                val value = values[key]
                defaults.add(mapOf("key" to "$file/$key".take(512), "type" to typeName(value), "bytes" to size(value)))
            }
        }
        val listing = files.list(1000)
        val cache = files.list(20_000, listOf("cache"))
        return mapOf(
            "defaults" to defaults,
            "files" to listing.entries.map {
                mapOf("path" to it.path, "bytes" to it.bytes, "modifiedMs" to it.modifiedMs)
            },
            "cacheBytes" to cache.entries.sumOf { it.bytes },
            "truncated" to (cut || listing.truncated),
        )
    }

    private fun preference(key: String): Map<String, Any?> {
        val slash = key.indexOf('/')
        if (slash < 0) throw InspectError.arguments()
        val file = key.substring(0, slash)
        val name = key.substring(slash + 1)
        // Asking for a missing file would create it.
        if (file !in preferenceFiles()) throw InspectError.notFound()
        val values = context.getSharedPreferences(file, Context.MODE_PRIVATE).all
        if (name !in values) throw InspectError.notFound()
        val value = values[name]
        return mapOf(
            "key" to key, "type" to typeName(value),
            "value" to if (Redaction.sensitive(name) || Redaction.sensitive(file)) Redaction.MARK else Redaction.value(value),
        )
    }

    // screen

    private fun className(value: Any) = ViewTreeCapture.clean(value.javaClass.name, 200)

    private fun call(target: Any, method: String): Any? = try {
        target.javaClass.getMethod(method).invoke(target)
    } catch (_: ReflectiveOperationException) {
        null
    }

    private fun screen(withViews: Boolean): Map<String, Any?> {
        val activities = ActivityTracker.activities
        val resumed = ActivityTracker.resumed
        val controllers = ArrayList<Map<String, Any?>>()
        var truncated = false
        fun add(item: Any, parent: Int?, title: CharSequence?, visible: Boolean?): Int? {
            if (controllers.size >= 200) {
                truncated = true
                return null
            }
            controllers.add(
                mapOf(
                    "index" to controllers.size, "parent" to parent, "class" to className(item),
                    "title" to title?.let { ViewTreeCapture.clean(it, 120) },
                    "relation" to if (parent == null) "root" else "child", "visible" to visible,
                ),
            )
            return controllers.size - 1
        }
        // AndroidX fragments are reached by reflection so the kit needs no dependency on them.
        fun visit(manager: Any?, parent: Int, depth: Int) {
            val list = manager?.let { call(it, "getFragments") } as? List<*> ?: return
            for (fragment in list.filterNotNull()) {
                val index = add(fragment, parent, null, call(fragment, "isVisible") as? Boolean) ?: return
                if (depth < 20 && call(fragment, "isAdded") == true) {
                    visit(call(fragment, "getChildFragmentManager"), index, depth + 1)
                }
            }
        }
        for (activity in activities) {
            val visible = activity.window.peekDecorView()?.let { it.isShown && it.windowVisibility == View.VISIBLE }
            val index = add(activity, null, activity.title, visible == true) ?: break
            visit(call(activity, "getSupportFragmentManager"), index, 0)
            @Suppress("DEPRECATION")
            visit(activity.fragmentManager, index, 0)
        }
        val current = resumed ?: activities.lastOrNull()
        val roots = if (Build.VERSION.SDK_INT >= 29) {
            WindowInspector.getGlobalWindowViews()
        } else {
            listOfNotNull(current?.window?.peekDecorView())
        }
        val focused = roots.firstOrNull { it.hasWindowFocus() }?.findFocus() ?: current?.currentFocus
        val configuration = (current ?: context).resources.configuration
        val display = context.getSystemService(DisplayManager::class.java)?.getDisplay(Display.DEFAULT_DISPLAY)
        val size = Point()
        @Suppress("DEPRECATION")
        display?.getRealSize(size)
        val night = configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
        val result = linkedMapOf<String, Any?>(
            "top" to resumed?.let(::className),
            "controllers" to controllers,
            "firstResponder" to focused?.let(::className),
            "style" to if (night == Configuration.UI_MODE_NIGHT_YES) "dark" else "light",
            "textSize" to configuration.fontScale.toString(),
            "orientation" to
                if (configuration.orientation == Configuration.ORIENTATION_LANDSCAPE) "landscape" else "portrait",
            "size" to display?.let { listOf(size.x, size.y) },
        )
        if (truncated) result["truncated"] = true
        if (withViews) result["views"] = views.capture(SCREEN_VIEW_COST)
        return result
    }

    // push

    private fun push(): Map<String, Any?> {
        val manager = context.getSystemService(NotificationManager::class.java) ?: throw InspectError.unavailable()
        val permission = Manifest.permission.POST_NOTIFICATIONS
        val unasked = Build.VERSION.SDK_INT >= 33 &&
            context.checkSelfPermission(permission) != PackageManager.PERMISSION_GRANTED &&
            context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_PERMISSIONS)
                .requestedPermissions?.contains(permission) == true
        val active = manager.activeNotifications
        val delivered = active.take(50).map {
            val extras = it.notification.extras
            fun text(key: String, limit: Int) =
                extras.getCharSequence(key)?.let { value -> Redaction.text(value.toString()).take(limit) }
            mapOf(
                "id" to (it.tag?.let { tag -> "$tag:${it.id}" } ?: it.id.toString()).take(256),
                "title" to text("android.title", 500), "body" to text("android.text", 1000), "userInfo" to null,
            )
        }
        val result = linkedMapOf<String, Any?>(
            "authorization" to when {
                unasked -> "notDetermined"
                manager.areNotificationsEnabled() -> "authorized"
                else -> "denied"
            },
            "registered" to null, "delivered" to delivered, "pending" to null, "received" to PushLog.received(),
        )
        if (active.size > 50) result["truncated"] = true
        return result
    }
}
