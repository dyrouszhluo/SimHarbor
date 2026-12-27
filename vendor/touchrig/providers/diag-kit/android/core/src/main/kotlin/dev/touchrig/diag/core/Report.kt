package dev.touchrig.diag.core

data class Frame(
    val symbol: String?,
    val file: String? = null,
    val line: Int? = null,
    val inApp: Boolean = false,
    val image: String? = null,
    val offset: Long? = null,
) {
    fun toMap(): Map<String, Any?> = linkedMapOf(
        "image" to image, "uuid" to null, "arch" to null, "offset" to offset,
        "symbol" to symbol, "file" to file, "line" to line, "inApp" to inApp,
    )
}

data class AppInfo(val id: String, val version: String?, val build: String?) {
    fun toMap(): Map<String, Any?> = linkedMapOf("id" to id, "version" to version, "build" to build)
}

object Report {
    const val MAX_FRAMES = 64

    fun build(
        id: String,
        kind: String,
        capturedAt: Long,
        launchId: String,
        app: AppInfo,
        os: String?,
        deviceModel: String?,
        type: String,
        signal: String?,
        reason: String?,
        thread: String?,
        frames: List<Frame>,
    ): Map<String, Any?> = linkedMapOf(
        "version" to 1, "id" to id, "platform" to "android", "kind" to kind, "capturedAt" to capturedAt,
        "launchId" to launchId, "app" to app.toMap(), "os" to os, "deviceModel" to deviceModel,
        "exception" to linkedMapOf(
            "type" to Redactor.text(type, Redactor.MAX_VALUE),
            "signal" to signal,
            "reason" to reason?.let { Redactor.text(it) },
        ),
        "thread" to thread?.let { Redactor.text(it, Redactor.MAX_VALUE) },
        "frames" to frames.take(MAX_FRAMES).map { it.toMap() },
        "logs" to emptyList<Any>(),
    )

    /** Serialises the report, dropping the oldest logs and then the outermost frames until it fits. */
    fun encode(report: Map<String, Any?>, logs: List<Map<String, Any?>>, maxBytes: Int): String? {
        var keptLogs = logs
        var frames = (report["frames"] as? List<*>).orEmpty()
        while (true) {
            val copy = LinkedHashMap(report)
            copy["frames"] = frames
            copy["logs"] = keptLogs
            val text = Json.write(copy)
            if (text.toByteArray().size <= maxBytes) return text
            when {
                keptLogs.isNotEmpty() -> keptLogs = keptLogs.drop(maxOf(1, keptLogs.size / 4))
                frames.isNotEmpty() -> frames = frames.take(frames.size / 2)
                else -> return null
            }
        }
    }
}
