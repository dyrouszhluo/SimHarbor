package dev.touchrig.diag.core

/** Redacts and writes log and event lines on the worker thread. */
class Logger(
    private val store: LogStore,
    private val worker: SerialWorker,
    private val launchId: String,
    private val minLevel: DiagLevel = DiagLevel.DEBUG,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private var seq = 0L

    fun log(level: DiagLevel, module: String, message: String, fields: Map<String, Any?> = emptyMap(), traceId: String? = null) {
        if (level < minLevel) return
        enqueue("log", level, module, message, fields, traceId)
    }

    fun event(name: String, fields: Map<String, Any?> = emptyMap()) =
        enqueue("event", DiagLevel.INFO, "event", name, fields, null)

    private fun enqueue(kind: String, level: DiagLevel, module: String, message: String, fields: Map<String, Any?>, traceId: String?) {
        val ts = clock()
        // Snapshot on the caller's thread so later mutation of the map or its values has no effect.
        val copy = LinkedHashMap<String, Any?>()
        try {
            for ((key, value) in fields) {
                if (copy.size >= Redactor.MAX_FIELDS) break
                if (value == null) continue
                copy[key] = if (value is Int || value is Long || value is Boolean) value else value.toString()
            }
        } catch (_: RuntimeException) {
        }
        // Errors are never dropped by a full backlog.
        worker.submit(droppable = level != DiagLevel.ERROR) {
            val number = ++seq
            write@{
                store.append(
                    Json.write(
                        linkedMapOf(
                            "v" to 1, "seq" to number, "ts" to ts, "launchId" to launchId, "kind" to kind,
                            "level" to level.name.lowercase(java.util.Locale.ROOT),
                            "module" to Redactor.text(module, Redactor.MAX_NAME),
                            "message" to Redactor.text(message),
                            "fields" to Redactor.fields(copy),
                            "traceId" to traceId?.let { Redactor.text(it, Redactor.MAX_NAME) },
                        ),
                    ),
                )
            }
        }
    }
}
