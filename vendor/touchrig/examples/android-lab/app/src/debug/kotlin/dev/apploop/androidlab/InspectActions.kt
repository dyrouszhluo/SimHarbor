package dev.apploop.androidlab

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Handler
import android.os.Looper
import dev.apploop.runtime.RuntimeKit
import dev.apploop.runtime.android.AndroidRuntimeBridge
import dev.apploop.runtime.android.NetworkCapture
import java.io.File
import java.io.IOException
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response

/** Actions that give `android inspect` synthetic data to read. Debug builds only. */
internal fun registerInspectActions(kit: RuntimeKit, context: Context) {
    val client by lazy { OkHttpClient.Builder().addInterceptor(NetworkCapture.okHttpInterceptor()).build() }

    kit.registerAction("seed-inspect") { seedInspect(context) }
    kit.registerAction("send-request", mapOf("target" to setOf("refused", "example"))) { args ->
        val url = if (args["target"] == "refused") "http://127.0.0.1:9/lab?token=abc" else "https://example.com/"
        client.newCall(Request.Builder().url(url).build()).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = Unit
            override fun onResponse(call: Call, response: Response) {
                // The body is captured as the app reads it.
                response.use { runCatching { it.body?.bytes() } }
            }
        })
    }
    // Delayed so the action is answered before the main thread stops.
    kit.registerAction("hang") {
        Handler(Looper.getMainLooper()).postDelayed({ Thread.sleep(20_000) }, 200)
    }
    kit.registerAction("notify") { postNotification(context) }
}

private fun seedInspect(context: Context) {
    context.getSharedPreferences("lab", Context.MODE_PRIVATE).edit()
        .putString("greeting", "hello").putString("authToken", "synthetic-token").commit()
    File(context.filesDir, "lab.json").writeText("{\"name\":\"Demo\",\"token\":\"synthetic-token\"}")
    context.deleteDatabase("lab.db")
    val database = context.openOrCreateDatabase("lab.db", Context.MODE_NO_LOCALIZED_COLLATORS, null)
    try {
        database.execSQL("CREATE TABLE notes(id INTEGER PRIMARY KEY, title TEXT)")
        database.execSQL("INSERT INTO notes(title) VALUES ('First'), ('Second'), ('Third')")
        database.execSQL("CREATE TABLE accounts(id INTEGER PRIMARY KEY, name TEXT, authToken TEXT)")
        database.execSQL("INSERT INTO accounts(name, authToken) VALUES ('Demo', 'synthetic-token')")
        database.execSQL("CREATE VIEW account_view(a, b) AS SELECT id, authToken FROM accounts")
    } finally {
        database.close()
    }
}

/** Android 13+ shows it only after `adb shell pm grant <package> android.permission.POST_NOTIFICATIONS`. */
private fun postNotification(context: Context) {
    val title = "Android Lab"
    val body = "Synthetic notification"
    AndroidRuntimeBridge.recordPush(mapOf("title" to title, "body" to body, "authToken" to "synthetic-token"))
    val manager = context.getSystemService(NotificationManager::class.java)
    manager.createNotificationChannel(NotificationChannel("lab", title, NotificationManager.IMPORTANCE_DEFAULT))
    manager.notify(1, Notification.Builder(context, "lab").setSmallIcon(android.R.drawable.ic_dialog_info)
        .setContentTitle(title).setContentText(body).build())
}
