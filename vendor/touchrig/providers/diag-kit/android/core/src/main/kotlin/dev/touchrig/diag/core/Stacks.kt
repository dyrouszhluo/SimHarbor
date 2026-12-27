package dev.touchrig.diag.core

object Stacks {
    private val system = listOf(
        "java.", "javax.", "jdk.", "sun.", "libcore.", "dalvik.", "android.", "androidx.", "com.android.", "kotlin.", "kotlinx.",
    )

    fun rootCause(throwable: Throwable): Throwable {
        val seen = HashSet<Throwable>()
        var current = throwable
        while (seen.add(current)) current = current.cause ?: break
        return current
    }

    fun frames(throwable: Throwable, inAppPrefixes: List<String>): List<Frame> = markInApp(
        throwable.stackTrace.take(Report.MAX_FRAMES).map {
            Frame(
                symbol = Redactor.truncate("${it.className}.${it.methodName}", 512),
                file = it.fileName?.let { name -> Redactor.truncate(name, 256) },
                line = it.lineNumber.takeIf { number -> number > 0 },
            )
        },
        inAppPrefixes,
    )

    /**
     * Java frames under the given packages are in the app. If none match (typically after R8 renamed
     * them), every frame outside the platform namespaces counts instead. Native frames keep their flag.
     */
    fun markInApp(frames: List<Frame>, prefixes: List<String>): List<Frame> {
        fun matches(frame: Frame) = prefixes.any { frame.symbol?.startsWith(it.trimEnd('.') + ".") == true }
        val anyMatch = frames.any { it.image == null && matches(it) }
        return frames.map { frame ->
            val symbol = frame.symbol
            if (frame.image != null) frame
            else frame.copy(
                inApp = if (anyMatch) matches(frame) else symbol != null && system.none { symbol.startsWith(it) },
            )
        }
    }
}
