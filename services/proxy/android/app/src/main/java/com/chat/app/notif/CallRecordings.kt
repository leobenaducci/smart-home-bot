package com.chat.app.notif

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.webkit.CookieManager
import com.chat.app.AppLog
import com.chat.app.ntfy.NtfyClientService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink
import okio.source
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * The calls the phone's own dialer recorded, handed to the house to be written
 * down. No app but the dialer may record a call; this only picks up the files
 * it leaves in Recordings/Call.
 *
 * Off until its owner turns it on, and only while the house itself answers (its
 * wifi or the VPN): a call is not sent over the internet. The copy of the portal
 * out there also says "at home" to this house's own address, so what counts is
 * who picks up the connection ([nearby]). A call made elsewhere waits in the
 * phone, where it stays afterwards too.
 */
object CallRecordings {
    private const val TAG = "AlfredCalls"
    private const val PREFS = "calls"
    private const val ON = "on"
    private const val SINCE = "since"        // seconds: nothing recorded before it is ours
    private const val DONE = "done"          // MediaStore ids already handed over
    private const val SETTLE_MS = 15_000L    // between two looks at a file that may still be growing
    private const val RETRY_MS = 5 * 60_000L
    private const val RETRY_MAX_MS = 6 * 3600_000L

    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val http by lazy {
        OkHttpClient.Builder().connectTimeout(8, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS).readTimeout(60, TimeUnit.SECONDS)
            .followRedirects(false)
            .addNetworkInterceptor { c ->
                if (!nearby(c.connection()?.route()?.socketAddress?.address)) throw IOException("not the house itself")
                c.proceed(c.request())
            }.build()
    }
    private var wait = RETRY_MS
    private var observer: ContentObserver? = null
    private var pass: Runnable? = null
    /** How long each new file was at the last look. One still being written is longer at the next. */
    private val lengths = mutableMapOf<Long, Long>()

    val permission = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU)
        Manifest.permission.READ_MEDIA_AUDIO else Manifest.permission.READ_EXTERNAL_STORAGE

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun on(ctx: Context) = prefs(ctx).getBoolean(ON, false)
    fun allowed(ctx: Context) = ctx.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    /** From the day before it is turned on, so the call made to try it counts; older ones stay the phone's. */
    fun set(ctx: Context, on: Boolean) {
        val p = prefs(ctx)
        if (on && !on(ctx)) p.edit().putLong(SINCE, System.currentTimeMillis() / 1000 - 86400).apply()
        p.edit().putBoolean(ON, on).apply()
        if (on) watch(ctx) else unwatch(ctx)
    }

    /** Look now, and again whenever the phone saves a sound. */
    fun watch(ctx: Context) {
        val app = ctx.applicationContext
        if (!on(app) || !allowed(app)) return
        if (observer == null) {
            val o = object : ContentObserver(main) {
                override fun onChange(selfChange: Boolean) = soon(app)
            }
            runCatching {
                app.contentResolver.registerContentObserver(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, true, o)
                observer = o
            }
        }
        soon(app)
    }

    private fun unwatch(ctx: Context) {
        observer?.let { o -> runCatching { ctx.applicationContext.contentResolver.unregisterContentObserver(o) } }
        observer = null
        pass?.let { main.removeCallbacks(it) }
    }

    private fun soon(app: Context, ms: Long = SETTLE_MS) { main.post {
        pass?.let { main.removeCallbacks(it) }
        val r = Runnable { io.execute { runCatching { handOver(app) }.onFailure { AppLog.report(app, TAG, "failed", it) } } }
        pass = r
        main.postDelayed(r, ms)
    } }

    private class Rec(val id: Long, val name: String, val ts: Long)

    private fun found(ctx: Context): List<Rec> {
        val m = MediaStore.Audio.Media.EXTERNAL_CONTENT_URI
        val path = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) MediaStore.MediaColumns.RELATIVE_PATH
            else @Suppress("DEPRECATION") MediaStore.MediaColumns.DATA
        return ctx.contentResolver.query(m, arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME,
            MediaStore.MediaColumns.DATE_ADDED),
            "($path LIKE ? OR $path LIKE ?) AND ${MediaStore.MediaColumns.DATE_ADDED} >= ?",
            arrayOf("%Recordings/Call/%", "Call/%", prefs(ctx).getLong(SINCE, 0L).toString()),
            MediaStore.MediaColumns.DATE_ADDED)?.use { c ->
            buildList { while (c.moveToNext()) add(Rec(c.getLong(0), c.getString(1).orEmpty(), c.getLong(2))) }
        }.orEmpty().filter { it.name.isNotBlank() }
    }

    /** The file's own length, not MediaStore's, which is what it was when last scanned. */
    private fun length(ctx: Context, uri: Uri): Long = runCatching {
        ctx.contentResolver.openFileDescriptor(uri, "r")?.use { it.statSize } ?: 0L
    }.getOrDefault(0L)

    private fun request(path: String): Request.Builder {
        val u = NtfyClientService.API_BASE.trimEnd('/') + path
        val b = Request.Builder().url(u).header("X-Alfred-App", "1")
        CookieManager.getInstance().getCookie(u)?.takeIf { it.isNotBlank() }?.let { b.header("Cookie", it) }
        return b
    }

    private fun atHome(): Boolean = runCatching {
        http.connectionPool.evictAll()     // never a connection left from another network
        http.newCall(request("/chat/apps").build()).execute().use { r ->
            r.isSuccessful && JSONObject(r.body?.string().orEmpty()).optBoolean("at_home")
        }
    }.getOrDefault(false)

    private fun handOver(ctx: Context) {
        if (!on(ctx) || !allowed(ctx)) return
        val done = prefs(ctx).getStringSet(DONE, emptySet()).orEmpty().toMutableSet()
        val all = found(ctx)
        val new = all.filter { it.id.toString() !in done }
        if (new.isEmpty()) return
        // A call going on: what is being recorded now is not finished.
        if (ctx.getSystemService(AudioManager::class.java)?.mode == AudioManager.MODE_IN_CALL) {
            soon(ctx)
            return
        }
        val whole = new.mapNotNull { rec ->
            val uri = ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, rec.id)
            val size = length(ctx, uri)
            if (size > 0 && lengths.put(rec.id, size) == size) Triple(rec, uri, size) else null
        }
        // Seen once, or longer than last time: look again. An empty one says when it changes.
        if (new.any { r -> (lengths[r.id] ?: 0L) > 0 && whole.none { it.first.id == r.id } }) soon(ctx)
        if (whole.isEmpty()) return
        if (!atHome()) return again(ctx)      // away, or the house is restarting
        for ((rec, uri, size) in whole) {
            val code = runCatching {
                http.newCall(request("/chat/calls/recording").post(MultipartBody.Builder().setType(MultipartBody.FORM)
                    .addFormDataPart("name", rec.name).addFormDataPart("ts", rec.ts.toString())
                    .addFormDataPart("file", "call.m4a", body(ctx, uri, size)).build()).build())
                    .execute().use { it.code }
            }.getOrDefault(0)
            // Never the name: it says who the call was with.
            AppLog.report(ctx, TAG, "a recording of ${size / 1024} KB handed over: $code")
            if (code !in 200..299 && code != 413) {
                again(ctx)
                if (code == 0 || code == 401 || code == 404) return     // the house, not this recording
                continue
            }
            wait = RETRY_MS
            done += rec.id.toString()
            prefs(ctx).edit().putStringSet(DONE, done.filter { d -> all.any { it.id.toString() == d } }.toSet()).apply()
        }
    }

    /** Later, and later still each time it goes on failing. */
    private fun again(ctx: Context) {
        soon(ctx, wait)
        wait = minOf(wait * 2, RETRY_MAX_MS)
    }

    private fun body(ctx: Context, uri: Uri, size: Long) = object : RequestBody() {
        override fun contentType() = "audio/mp4".toMediaType()
        override fun contentLength() = size
        override fun writeTo(sink: BufferedSink) {
            ctx.contentResolver.openInputStream(uri)!!.source().use { sink.writeAll(it) }
        }
    }
}
