package dev.simharbor.cutleaf

import android.util.JsonReader
import android.util.JsonToken
import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption

/** A private, bounded table of uniformly sampled values, independent of the reference trace. */
internal class ScrollPlayback private constructor(val durationMs: Double, val progress: FloatArray) {
    companion object {
        fun read(directory: File): ScrollPlayback {
            val file = File(directory, "SimHarborMotion.json")
            require(Files.isRegularFile(file.toPath(), LinkOption.NOFOLLOW_LINKS) && file.length() in 1..16384L)
            JsonReader(file.reader(Charsets.UTF_8)).use { reader ->
                var duration: Double? = null
                var hasFormat = false
                val values = mutableListOf<Float>()
                reader.beginObject()
                while (reader.hasNext()) {
                    when (reader.nextName()) {
                        "format" -> {
                            require(!hasFormat && reader.peek() == JsonToken.STRING)
                            require(reader.nextString() == "simharbor-playback/v1")
                            hasFormat = true
                        }
                        "durationMs" -> {
                            require(duration == null && reader.peek() == JsonToken.NUMBER)
                            val ms = reader.nextDouble()
                            require(ms in 50.0..5000.0)
                            duration = ms
                        }
                        "progress" -> {
                            require(values.isEmpty())
                            reader.beginArray()
                            while (reader.hasNext()) {
                                require(values.size < 601 && reader.peek() == JsonToken.NUMBER)
                                val point = reader.nextDouble()
                                require(point in -1.0..2.0 && (values.isNotEmpty() || point == 0.0))
                                values.add(point.toFloat())
                                if (!reader.hasNext()) require(point == 1.0)
                            }
                            reader.endArray()
                            require(values.size >= 2)
                        }
                        else -> error("Unknown playback field")
                    }
                }
                reader.endObject()
                require(reader.peek() == JsonToken.END_DOCUMENT && hasFormat && values.isNotEmpty())
                return ScrollPlayback(requireNotNull(duration), values.toFloatArray())
            }
        }
    }
}
