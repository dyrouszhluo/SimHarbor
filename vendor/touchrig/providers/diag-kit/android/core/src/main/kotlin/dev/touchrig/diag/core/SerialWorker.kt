package dev.touchrig.diag.core

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * One background thread running tasks in submission order. Submitting never blocks on I/O.
 * Droppable tasks (non-error log lines) are discarded when the backlog is full.
 */
class SerialWorker(private val capacity: Int = 2000, name: String = "touchrig-diag") {
    private class Item(val droppable: Boolean, val task: () -> Unit)

    private val queue = ArrayDeque<Item>()
    private var droppableCount = 0
    private val lock = Object()
    private val thread = Thread({ run() }, name).apply { isDaemon = true }

    init {
        thread.start()
    }

    /** [prepare] runs under the queue lock, so anything it numbers matches execution order. */
    fun submit(droppable: Boolean = false, prepare: () -> (() -> Unit)): Boolean {
        synchronized(lock) {
            if (droppable) {
                if (droppableCount >= capacity) return false
                droppableCount++
            }
            queue.addLast(Item(droppable, prepare()))
            lock.notifyAll()
        }
        return true
    }

    /** Waits until everything submitted before this call has run. */
    fun flush(timeoutMillis: Long): Boolean {
        if (Thread.currentThread() === thread) return false
        val latch = CountDownLatch(1)
        submit { { latch.countDown() } }
        return try {
            latch.await(timeoutMillis, TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            false
        }
    }

    private fun run() {
        while (true) {
            val item = synchronized(lock) {
                while (queue.isEmpty()) lock.wait()
                queue.removeFirst().also { if (it.droppable) droppableCount-- }
            }
            try {
                item.task()
            } catch (_: Throwable) {
                // Diagnostics must never take the app down.
            }
        }
    }
}
