package dev.simharbor.cutleaf

import android.animation.ValueAnimator
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.view.Choreographer
import android.view.Gravity
import android.view.View
import android.view.animation.LinearInterpolator
import android.widget.FrameLayout
import android.widget.ScrollView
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
    private val scrollTarget = "lab-scroll"
    private val replayTarget = "lab-replay"
    private var scroll: ScrollView? = null
    private val cards = mutableMapOf<String, Card>()
    private val goals = mutableMapOf<String, Float>()
    private var animation: ValueAnimator? = null
    private var scrollDriver: Choreographer.FrameCallback? = null
    private val watch = AnimationWatch(editor, kit, names + listOf("timeline", "playhead"), ::prepare, ::clear)

    init {
        // ScrollView can update its scroll position during draw. Observe both
        // cards together after traversal when comparing them on the same clock.
        watch.afterTraversalFor(replayTarget)
        watch.register("playhead", { editor.findViewById<Timeline>(R.id.timeline) }, localBounds = { view, rect ->
            val x = (view as Timeline).playheadX()
            rect.set(x - density, 20 * density, x + density, view.height.toFloat())
        })
        for (name in names + scrollTarget + replayTarget) {
            watch.register(name, { cards[name]?.takeIf { it.painted } }, goal = { view, value ->
                val offset = if (name == scrollTarget) scroll?.scrollY ?: 0 else 0
                value[1] += (goals[name] ?: 0f) + (offset - view.translationY) / density
                value
            })
        }
        val scenes = setOf("sheet", "sheet-wrong-way", "pair", "pair-drift",
            "system-scroll", "fitted-scroll", "linear-scroll", "paired-scroll")
        kit.registerAction("animate", mapOf("scene" to scenes)) {
            animate(it.getValue("scene"))
        }
    }

    private fun px(dp: Int) = (dp * density).roundToInt()

    private inner class Card(private val fill: Int, private val marker: Boolean = false) : View(editor) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        var painted = false
            set(value) {
                field = value
                invalidate()
            }

        override fun onDraw(canvas: Canvas) {
            if (!painted) return
            paint.color = fill
            val radius = (if (marker) 12 else MotionSpec.radius) * density
            canvas.drawRoundRect(0f, 0f, width.toFloat(), height.toFloat(), radius, radius, paint)
            paint.color = Color.WHITE
            val dot = (if (marker) 12 else MotionSpec.dot) * density
            canvas.drawCircle(width / 2f, height / 2f, dot / 2, paint)
        }
    }

    private fun prepare(targets: List<String>) {
        val fixtures = (names + scrollTarget + replayTarget).filter { it in targets }
        if (fixtures.isEmpty()) return
        // An explicit scene owns the whole window. Mixed/default watches leave the editor visible.
        val isolated = fixtures.size == targets.size
        // The first immersive transition can open a system education window
        // over a fresh emulator. Scroll measurements only use the centre, so
        // keep the navigation bars and focus unchanged during those trials.
        stage.keepScreenOn = isolated
        if (isolated && scrollTarget !in fixtures) {
            val bars = WindowInsetsCompat.Type.navigationBars()
            restoreNavigation = ViewCompat.getRootWindowInsets(decor)?.isVisible(bars) == true
            if (restoreNavigation) WindowCompat.getInsetsController(editor.window, decor).hide(bars)
        }
        stage.setBackgroundColor(when {
            !isolated -> Color.TRANSPARENT
            scrollTarget in fixtures -> 0xfff2f6fc.toInt()
            else -> MotionSpec.background
        })
        decor.addView(stage, FrameLayout.LayoutParams(-1, -1))
        for (name in fixtures) {
            if (name == replayTarget) continue
            if (name == scrollTarget) {
                if (isolated && fixtures.size == 1) prepareScroll()
                if (isolated && fixtures.size == 2 && replayTarget in fixtures) {
                    prepareScroll()
                    cards[replayTarget] = addReplayCard(cards.getValue(scrollTarget))
                }
                continue
            }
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

    private fun prepareScroll() {
        val card = Card(0xff2563eb.toInt(), marker = true).apply { painted = true }
        cards[scrollTarget] = card
        val content = FrameLayout(editor)
        content.addView(card, FrameLayout.LayoutParams(px(176), px(40), Gravity.CENTER))
        // Centering in a viewport + 160dp tall child puts the card at center + 80dp.
        val viewport = object : ScrollView(editor) {
            override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
                content.minimumHeight = MeasureSpec.getSize(heightMeasureSpec) + px(160)
                super.onMeasure(widthMeasureSpec, heightMeasureSpec)
            }
        }
        viewport.isVerticalScrollBarEnabled = false
        viewport.overScrollMode = View.OVER_SCROLL_NEVER
        viewport.isFocusable = false
        viewport.addView(content, FrameLayout.LayoutParams(-1, -2))
        stage.addView(viewport, FrameLayout.LayoutParams(-1, -1))
        scroll = viewport
    }

    // lab-scroll remains the native card. The second card is a sibling of
    // the viewport, so it cannot inherit the ScrollView's changing offset.
    private fun addReplayCard(systemCard: Card): Card {
        val offset = decor.width / 4f
        systemCard.translationX = -offset
        val replay = Card(0xff2563eb.toInt(), marker = true).apply {
            painted = true
            translationX = offset
        }
        val params = FrameLayout.LayoutParams(px(176), px(40), Gravity.CENTER)
        params.topMargin = px(80)
        stage.addView(replay, params)
        return replay
    }

    private fun animateScroll(scene: String) {
        val viewport = checkNotNull(scroll) { "Start a watch for lab-scroll" }
        val card = cards.getValue(scrollTarget)
        check(goals.isEmpty() && card.isLaidOut && card.painted) { "Start a fresh lab-scroll-only watch" }
        val paired = scene == "paired-scroll"
        val playback = when (scene) {
            "fitted-scroll", "paired-scroll" -> ScrollPlayback.read(editor.filesDir)
            "linear-scroll" -> runCatching { ScrollPlayback.read(editor.filesDir) }.getOrNull()
            else -> null
        }
        val animatedCard = if (paired) cards[replayTarget] ?: addReplayCard(card) else card
        val distance = px(160)
        // The stationary paired pre-roll has no pending scroll yet.
        goals[scrollTarget] = if (paired) 0f else -distance / density
        val clock = Choreographer.getInstance()
        // Only the duration is shared with the linear control.
        val values = if (paired || scene == "fitted-scroll") {
            checkNotNull(playback).progress
        } else floatArrayOf(0f, 1f)
        val duration = playback?.durationMs ?: 250.0
        val driver = object : Choreographer.FrameCallback {
            private var start = -1L
            private var waiting = 0
            private var ready = !paired

            override fun doFrame(frameTimeNanos: Long) {
                if (scrollDriver !== this) return
                if (!ready) {
                    // Give screen recording a stationary pair after both cards are laid out.
                    ready = animatedCard.isLaidOut
                    if (ready) clock.postFrameCallbackDelayed(this, 200L) else clock.postFrameCallback(this)
                    return
                }
                if (start < 0) {
                    // The Android animation clock advances in whole milliseconds.
                    // At 60 Hz the second interval can end at 33 or 34 ms. Start
                    // independent scenes in the middle third of a millisecond, or after
                    // six refreshes if the device has no such phase. Never alter
                    // measured timestamps or adjust timing after motion begins.
                    if (!paired && frameTimeNanos % 1_000_000L !in 333_333L..666_666L && ++waiting < 6) {
                        clock.postFrameCallback(this)
                        return
                    }
                    start = frameTimeNanos
                    if (paired) {
                        goals[scrollTarget] = -distance / density
                        goals[replayTarget] = -distance / density
                    }
                    // Paired playback starts both tracks on this same callback, without
                    // selecting a clock phase or consulting the native scroll position.
                    if (paired || scene == "system-scroll") {
                        viewport.smoothScrollBy(0, distance)
                        if (!paired) {
                            scrollDriver = null
                            return
                        }
                    }
                }
                // ScrollView starts and ticks on the animation clock. Truncate
                // each timestamp separately so 16.9 -> 33.1 ms spans 17 ms,
                // retaining subpixel positions throughout the interpolation.
                val elapsedMs = frameTimeNanos / 1_000_000L - start / 1_000_000L
                val t = (elapsedMs / duration).coerceIn(0.0, 1.0)
                val x = t * (values.size - 1)
                val i = minOf(x.toInt(), values.size - 2)
                animatedCard.translationY = -distance * (values[i] + (values[i + 1] - values[i]) * (x - i).toFloat())
                if (t < 1) clock.postFrameCallback(this) else scrollDriver = null
            }
        }
        scrollDriver = driver
        clock.postFrameCallback(driver)
    }

    private fun animate(scene: String) {
        if (scene.endsWith("-scroll")) return animateScroll(scene)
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
        scrollDriver?.let { Choreographer.getInstance().removeFrameCallback(it) }
        scrollDriver = null
        animation?.cancel()
        animation = null
        scroll = null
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
