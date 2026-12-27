package dev.simharbor.cutleaf

import android.animation.ValueAnimator
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.view.Gravity
import android.view.View
import android.view.animation.LinearInterpolator
import android.widget.FrameLayout
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import dev.apploop.runtime.RuntimeKit
import dev.simharbor.watch.AnimationWatch
import kotlin.math.roundToInt

/** The fixtures share the editor window without changing its project, input or playback state. */
internal class MotionLab(private val editor: EditorActivity, kit: RuntimeKit) : AutoCloseable {
    private val decor = editor.window.decorView as FrameLayout
    private val stage = FrameLayout(editor).apply {
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
    }
    private var restoreNavigation = false
    private val density = editor.resources.displayMetrics.density
    private val names = listOf("lab-sheet", "lab-pair-a", "lab-pair-b")
    private val cards = mutableMapOf<String, Card>()
    private val goals = mutableMapOf<String, Float>()
    private var animation: ValueAnimator? = null
    private val watch = AnimationWatch(editor, kit, names + listOf("timeline", "playhead"), ::prepare, ::clear)

    init {
        watch.register("playhead", { editor.findViewById<Timeline>(R.id.timeline) }, localBounds = { view, rect ->
            val x = (view as Timeline).playheadX()
            rect.set(x - density, 20 * density, x + density, view.height.toFloat())
        })
        for (name in names) {
            watch.register(name, { cards[name] }, goal = { view, value ->
                value[1] += (goals[name] ?: 0f) - view.translationY / density
                value
            })
        }
        kit.registerAction("animate", mapOf("scene" to setOf("sheet", "sheet-wrong-way", "pair", "pair-drift"))) {
            animate(it.getValue("scene"))
        }
    }

    private fun px(dp: Int) = (dp * density).roundToInt()

    private inner class Card(private val fill: Int) : View(editor) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        var painted = false
            set(value) {
                field = value
                invalidate()
            }

        override fun onDraw(canvas: Canvas) {
            if (!painted) return
            paint.color = fill
            canvas.drawRoundRect(0f, 0f, width.toFloat(), height.toFloat(), MotionSpec.radius * density, MotionSpec.radius * density, paint)
            paint.color = Color.WHITE
            canvas.drawCircle(width / 2f, height / 2f, MotionSpec.dot * density / 2, paint)
        }
    }

    private fun prepare(targets: List<String>) {
        val fixtures = names.filter { it in targets }
        if (fixtures.isEmpty()) return
        // An explicit scene owns the whole window. Mixed/default watches leave the editor visible.
        val isolated = fixtures.size == targets.size
        if (isolated) {
            val bars = WindowInsetsCompat.Type.navigationBars()
            restoreNavigation = ViewCompat.getRootWindowInsets(decor)?.isVisible(bars) == true
            if (restoreNavigation) WindowCompat.getInsetsController(editor.window, decor).hide(bars)
        }
        stage.setBackgroundColor(if (isolated) MotionSpec.background else Color.TRANSPARENT)
        decor.addView(stage, FrameLayout.LayoutParams(-1, -1))
        for (name in fixtures) {
            val sheet = name == "lab-sheet"
            val params = FrameLayout.LayoutParams(px(if (sheet) MotionSpec.cardWidth else MotionSpec.pairWidth), px(MotionSpec.height), Gravity.CENTER)
            params.bottomMargin = px(MotionSpec.travel / 2)
            val card = Card(if (name == "lab-pair-b") MotionSpec.secondary else MotionSpec.primary)
            card.painted = isolated && (sheet || "lab-sheet" !in fixtures)
            card.translationX = when (name) {
                "lab-pair-a" -> -(MotionSpec.pairWidth + MotionSpec.pairGap) * density / 2
                "lab-pair-b" -> (MotionSpec.pairWidth + MotionSpec.pairGap) * density / 2
                else -> 0f
            }
            stage.addView(card, params)
            cards[name] = card
        }
    }

    private fun animate(scene: String) {
        val pair = scene.startsWith("pair")
        val moving = if (pair) names.drop(1) else names.take(1)
        check(moving.all { it in cards } && goals.isEmpty()) { "Start a fresh watch for the scene's targets" }
        for ((name, card) in cards) card.painted = name in moving
        val dy = MotionSpec.travel.toFloat()
        for (name in moving) goals[name] = dy
        animation = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = MotionSpec.durationMs
            interpolator = LinearInterpolator()
            addUpdateListener {
                val t = it.animatedValue as Float
                val first = if (scene == "sheet-wrong-way") {
                    val at = MotionSpec.reverseAt
                    val y = MotionSpec.reverseY
                    if (t < at) y * t / at else y + (dy - y) * (t - at) / (1 - at)
                } else if (MotionSpec.easingQuadratic) dy * t * t else dy * t
                cards.getValue(moving.first()).translationY = first * density
                if (pair) {
                    val second = if (scene != "pair-drift") first else if (MotionSpec.pairLagEasingQuadratic) dy * t * t else dy * t
                    cards.getValue(moving.last()).translationY = second * density
                }
            }
            start()
        }
    }

    private fun clear() {
        animation?.cancel()
        animation = null
        if (stage.parent === decor) decor.removeView(stage)
        stage.removeAllViews()
        if (restoreNavigation) {
            WindowCompat.getInsetsController(editor.window, decor).show(WindowInsetsCompat.Type.navigationBars())
            restoreNavigation = false
        }
        cards.clear()
        goals.clear()
    }

    override fun close() = watch.close()
}
