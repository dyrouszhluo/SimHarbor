package dev.touchrig.diag.core

/** Extracts the main thread stack from the text ANR dump of the Android runtime. */
object AnrTrace {
    private val javaFrame = Regex("""^\s*at\s+([^\s(]+)\((.*)\)\s*$""")
    private val nativeFrame = Regex("""^\s*(?:native:\s*)?#\d+\s+pc\s+([0-9a-fA-F]+)\s+(\S+)(?:\s+\((.*)\))?""")
    private val symbolSuffix = Regex("""\+\d+$""")

    /** Returns null when the dump holds no readable main thread stack. */
    fun mainThread(trace: String, pid: Int, inAppPrefixes: List<String>): List<Frame>? {
        val lines = trace.split('\n')
        val header = lines.indexOfFirst { it.startsWith("----- pid $pid at ") }
        // A dump with process headers but none for this pid belongs to other processes.
        if (header < 0 && lines.any { it.startsWith("----- pid ") }) return null
        var index = header + 1
        while (index < lines.size && !lines[index].startsWith("\"main\" ")) {
            if (lines[index].startsWith("----- end ")) return null
            index++
        }
        val java = ArrayList<Frame>()
        val native = ArrayList<Frame>()
        index++
        while (index < lines.size && lines[index].isNotBlank() && !lines[index].startsWith("\"")) {
            val line = lines[index++]
            val managed = javaFrame.find(line)
            if (managed != null) {
                if (java.size < Report.MAX_FRAMES) java.add(javaFrame(managed.groupValues[1], managed.groupValues[2]))
                continue
            }
            val match = nativeFrame.find(line) ?: continue
            if (native.size >= Report.MAX_FRAMES) continue
            val path = match.groupValues[2]
            // The trailing group can also hold "(BuildId: ...)"; only the first pair names the symbol.
            val symbol = match.groupValues[3].substringBefore(") (").replace(symbolSuffix, "")
            native.add(
                Frame(
                    symbol = symbol.takeIf { it.isNotEmpty() && !it.startsWith("BuildId") }?.let { Redactor.truncate(it, 512) },
                    image = Redactor.truncate(path.substringAfterLast('/'), 256),
                    offset = match.groupValues[1].toLongOrNull(16),
                    inApp = path.startsWith("/data/"),
                ),
            )
        }
        val frames = java.ifEmpty { native }
        return if (frames.isEmpty()) null else Stacks.markInApp(frames, inAppPrefixes)
    }

    private fun javaFrame(symbol: String, location: String): Frame {
        val colon = location.lastIndexOf(':')
        val line = if (colon >= 0) location.substring(colon + 1).toIntOrNull() else null
        val file = (if (colon >= 0) location.substring(0, colon) else location)
            .takeUnless { it.equals("Native method", ignoreCase = true) || it == "Unknown Source" || it.isEmpty() }
        return Frame(Redactor.truncate(symbol, 512), file?.let { Redactor.truncate(it, 256) }, line?.takeIf { it > 0 })
    }
}
