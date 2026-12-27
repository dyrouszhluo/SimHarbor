package dev.simharbor.cutleaf

import android.app.Application
import dev.apploop.runtime.RuntimeField
import dev.apploop.runtime.RuntimeKit
import dev.apploop.runtime.RuntimeNetworkCompletion
import dev.apploop.runtime.RuntimeNetworkResult
import dev.apploop.runtime.RuntimeValue
import dev.apploop.runtime.android.AndroidRuntimeBridge
import kotlin.math.roundToInt

/** The bridge owns only the current editor. Never publish source names, URIs or video content. */
internal class CutleafDebug : Application(), EditorActivity.ObserverFactory {
    override fun attach(editor: EditorActivity): EditorActivity.Observer? {
        if (!AndroidRuntimeBridge.isOptedIn(editor.intent)) return null
        val kit = RuntimeKit()
        val filters = Project.Filter.values().map { it.name }.toSet()
        val project = editor::currentProject
        kit.observeRoute(setOf("editor", "export", "preview"), editor::screen)
        kit.observeStorage("clips", RuntimeField.IntField) { RuntimeValue.IntValue(project().clips().size) }
        kit.observeStorage("muted", RuntimeField.BooleanField) { RuntimeValue.BooleanValue(project().muted()) }
        kit.observeStorage("filter", RuntimeField.SymbolField(filters)) {
            RuntimeValue.SymbolValue(project().look().filter().name)
        }
        kit.observeStorage("durationMs", RuntimeField.IntField) {
            RuntimeValue.IntValue((project().duration() / project().speed().toDouble()).roundToInt())
        }
        kit.observeStorage("speedPercent", RuntimeField.IntField) {
            RuntimeValue.IntValue((100 * project().speed()).roundToInt())
        }
        kit.observeStorage("square", RuntimeField.BooleanField) {
            RuntimeValue.BooleanValue(project().ratio() == Project.Ratio.SQUARE)
        }
        kit.observeStorage("cropRatioMilli", RuntimeField.IntField) {
            val ratio = project().ratio()
            RuntimeValue.IntValue((1000.0 * ratio.width / ratio.height).roundToInt())
        }
        kit.observeStorage("brightness", RuntimeField.IntField) {
            RuntimeValue.IntValue(project().look().brightness())
        }
        kit.observeStorage("contrast", RuntimeField.IntField) {
            RuntimeValue.IntValue(project().look().contrast())
        }
        kit.observeStorage("saturation", RuntimeField.IntField) {
            RuntimeValue.IntValue(project().look().saturation())
        }
        kit.registerLog("editor.changed")
        kit.registerAction("mute", mapOf("value" to setOf("on", "off"))) { args ->
            if (project().muted() != (args["value"] == "on")) editor.updateProject(project().mute())
        }
        kit.registerAction("filter", mapOf("name" to filters)) { args ->
            editor.updateProject(project().filter(Project.Filter.valueOf(args.getValue("name"))))
        }

        // Simulate fetching an editing preset. A miss never makes a real network request.
        kit.registerEndpoint("preset", byteArrayOf())
        kit.registerAction("applyPreset") {
            val observation = kit.beginNetwork("preset")
            val response = kit.response("preset")
            val completion = if (response is RuntimeNetworkResult.Response)
                RuntimeNetworkCompletion.HttpStatus(response.status)
            else RuntimeNetworkCompletion.TransportFailure
            kit.finishNetwork(observation, completion, mockMatched = response != RuntimeNetworkResult.Denied)
            if (response is RuntimeNetworkResult.Response && response.status == 200) {
                editor.updateProject(project().filter(Project.Filter.Mono))
            }
        }
        val motion = MotionLab(editor, kit)
        val bridge = AndroidRuntimeBridge.startIfOptedIn(editor, editor.intent, kit) ?: run {
            motion.close()
            return null
        }
        return object : EditorActivity.Observer {
            override fun changed() = kit.log("editor.changed")
            override fun close(recreating: Boolean) {
                motion.close()
                bridge.stop(retainStreamConfiguration = recreating)
            }
        }
    }
}
