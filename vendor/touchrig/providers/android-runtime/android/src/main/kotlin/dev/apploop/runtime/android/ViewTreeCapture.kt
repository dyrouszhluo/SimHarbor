package dev.apploop.runtime.android

import android.app.Activity
import android.app.Application
import android.content.Context
import android.content.ContextWrapper
import android.graphics.Point
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.text.InputType
import android.text.method.PasswordTransformationMethod
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.view.inspector.WindowInspector
import android.widget.EditText
import android.widget.TextView
import java.lang.ref.WeakReference

private const val MAX_NODES = 1500
private const val MAX_DEPTH = 100
private const val MAX_COST = 480_000
private const val MAX_WALK_MS = 500L
private const val MAX_TEXT = 120

/**
 * Debug-only, on-demand description of the app's own windows, in full-screen pixels. Public platform
 * APIs only. Text of editable and password views is never read.
 */
internal class ViewTreeCapture(context: Context) : Application.ActivityLifecycleCallbacks {
    private val application = context.applicationContext as? Application
    private var activity = WeakReference(activityOf(context))

    fun open() {
        application?.registerActivityLifecycleCallbacks(this)
    }

    fun close() {
        application?.unregisterActivityLifecycleCallbacks(this)
    }

    override fun onActivityResumed(activity: Activity) {
        this.activity = WeakReference(activity)
    }

    override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) = Unit
    override fun onActivityStarted(activity: Activity) = Unit
    override fun onActivityPaused(activity: Activity) = Unit
    override fun onActivityStopped(activity: Activity) = Unit
    override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) = Unit
    override fun onActivityDestroyed(activity: Activity) = Unit

    /** Call on the main thread. Returns null when there is no attached window. */
    fun capture(maxCost: Int = MAX_COST): Map<String, Any?>? {
        // WindowInspector also reports dialogs and popups. Older releases only offer the Activity window.
        val roots = if (Build.VERSION.SDK_INT >= 29) {
            WindowInspector.getGlobalWindowViews()
        } else {
            listOfNotNull(activity.get()?.window?.peekDecorView())
        }.filter { root ->
            val flags = (root.layoutParams as? WindowManager.LayoutParams)?.flags ?: 0
            root.isAttachedToWindow && flags and WindowManager.LayoutParams.FLAG_SECURE == 0
        }
        val display = roots.firstNotNullOfOrNull { it.display } ?: return null
        val size = Point()
        @Suppress("DEPRECATION")
        display.getRealSize(size)
        val walk = Walk(size.x, size.y, maxCost)
        for (root in roots) walk.visit(root, null, 0, null)
        if (walk.nodes.isEmpty()) return null
        return mapOf(
            "unit" to "px", "width" to size.x, "height" to size.y,
            "truncated" to walk.truncated, "nodes" to walk.nodes,
        )
    }

    private class Walk(private val width: Int, private val height: Int, private val maxCost: Int) {
        val nodes = ArrayList<Map<String, Any?>>()
        var truncated = false
        private var cost = 0
        private var full = false
        private val deadline = SystemClock.uptimeMillis() + MAX_WALK_MS
        private val location = IntArray(2)
        private val findFragment = try {
            Class.forName("androidx.fragment.app.FragmentManager").getMethod("findFragment", View::class.java)
        } catch (_: ReflectiveOperationException) {
            null
        }

        fun visit(view: View, parent: Int?, depth: Int, inherited: String?) {
            if (full || view.visibility != View.VISIBLE || view.alpha < 0.01f) return
            if (depth > MAX_DEPTH || nodes.size >= MAX_NODES || SystemClock.uptimeMillis() > deadline) {
                truncated = true
                full = depth <= MAX_DEPTH
                return
            }
            view.getLocationOnScreen(location)
            val left = location[0].coerceAtLeast(0)
            val top = location[1].coerceAtLeast(0)
            val right = (location[0] + view.width).coerceAtMost(width)
            val bottom = (location[1] + view.height).coerceAtMost(height)
            val owner = fragmentOf(view) ?: inherited ?: activityOf(view.context)?.javaClass?.name
            // A password or editable view is reported without text, and its internals are not walked.
            val sensitive = isSensitive(view)
            var index = parent
            var level = depth
            if (left < right && top < bottom) {
                val node = linkedMapOf<String, Any?>(
                    "index" to nodes.size, "parent" to parent, "class" to clean(view.javaClass.name, 200),
                    "bounds" to listOf(left, top, right, bottom),
                )
                if (!sensitive) describe(view, node, owner)
                cost += 120 + node.values.sumOf { weight(it) }
                if (cost > maxCost) {
                    truncated = true
                    full = true
                    return
                }
                index = nodes.size
                level = depth + 1
                nodes.add(node)
            } else if (view !is ViewGroup || view.clipChildren) {
                return
            }
            if (sensitive || view !is ViewGroup) return
            for (i in 0 until view.childCount) {
                visit(view.getChildAt(i), index, level, owner)
            }
        }

        private fun describe(view: View, node: MutableMap<String, Any?>, owner: String?) {
            owner?.let { node["owner"] = clean(it, 200) }
            resourceName(view)?.let { node["resource"] = clean(it, 240) }
            val text = (view as? TextView)?.text?.takeIf { it.isNotEmpty() } ?: view.contentDescription
            text?.takeIf { it.isNotEmpty() }?.let { node["label"] = clean(it, MAX_TEXT) }
            if (view.alpha < 1f) node["alpha"] = view.alpha.toDouble()
            val background = view.background
            if (background is ColorDrawable) node["backgroundColor"] = color(background.color)
            if (background is GradientDrawable) {
                background.color?.let { node["backgroundColor"] = color(it.defaultColor) }
                val radius = background.cornerRadius
                if (radius > 0f && radius.isFinite()) node["cornerRadius"] = radius.toDouble()
            }
            if (view is TextView) {
                node["textColor"] = color(view.currentTextColor)
                val family = if (Build.VERSION.SDK_INT >= 34) view.typeface?.systemFontFamilyName else null
                val style = if (view.typeface?.isBold == true) "-bold" else ""
                node["font"] = mapOf("name" to clean((family ?: "default") + style, MAX_TEXT),
                    "size" to view.textSize.toDouble())
            }
        }

        private fun fragmentOf(view: View): String? = try {
            findFragment?.invoke(null, view)?.javaClass?.name
        } catch (_: ReflectiveOperationException) {
            null
        }
    }

    internal companion object {
        fun activityOf(context: Context?): Activity? {
            var current = context
            while (current is ContextWrapper) {
                if (current is Activity) return current
                current = current.baseContext
            }
            return null
        }

        fun isSensitive(view: View): Boolean {
            if (view is EditText || view.onCheckIsTextEditor()) return true
            if (view !is TextView) return false
            val variation = view.inputType and (InputType.TYPE_MASK_CLASS or InputType.TYPE_MASK_VARIATION)
            return view.transformationMethod is PasswordTransformationMethod || variation in setOf(
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD,
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD,
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD,
                InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD,
            )
        }

        fun resourceName(view: View): String? {
            // Generated ids have no package byte and no resource entry.
            if (view.id == View.NO_ID || view.id ushr 24 == 0) return null
            return try {
                val prefix = if (view.resources.getResourcePackageName(view.id) == "android") "android:" else ""
                prefix + view.resources.getResourceTypeName(view.id) + "/" + view.resources.getResourceEntryName(view.id)
            } catch (_: android.content.res.Resources.NotFoundException) {
                null
            }
        }

        /** At most [limit] code points, without control characters or unpaired surrogates. */
        fun clean(value: CharSequence, limit: Int): String {
            val out = StringBuilder()
            var i = 0
            var count = 0
            while (i < value.length && count < limit) {
                val point = Character.codePointAt(value, i)
                i += Character.charCount(point)
                out.appendCodePoint(if (Character.isISOControl(point) || point in 0xD800..0xDFFF) 32 else point)
                count++
            }
            return out.toString()
        }

        /** Upper bound of the ASCII-escaped JSON size the host measures. */
        fun weight(value: Any?): Int = when (value) {
            is String -> value.sumOf { if (it.code in 32..126 && it != '"' && it != '\\') 1.toInt() else 6 } + 16
            is Map<*, *> -> value.values.sumOf { weight(it) + 16 }
            is List<*> -> value.sumOf { weight(it) }
            else -> 16
        }

        fun color(argb: Int): String = "#%08X".format((argb shl 8) or (argb ushr 24))
    }
}
