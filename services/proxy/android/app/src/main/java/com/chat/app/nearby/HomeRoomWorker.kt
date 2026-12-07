package com.chat.app.nearby

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.webkit.CookieManager
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.chat.app.AppLog
import com.chat.app.ntfy.NtfyClientService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Which room this phone is in, every fifteen minutes, for the floor plan.
 *
 * Until now a phone was placed only while someone talked to Alfred (the chat
 * listens for two seconds before a request), so the plan could show the person
 * holding it and nobody else. This is the same two-second listen in the
 * background, posted to the devices service, which matches it against the
 * rooms calibrated on the Location page and keeps the result for that login.
 * Who may see it is the service's rule (an admin sees everyone, anyone else
 * only themselves -- household decision, 2026-12-06), not this worker's.
 *
 * Fifteen minutes is the shortest period WorkManager allows. Wi-Fi only
 * (UNMETERED): on mobile data the phone is not at home and the listen would
 * be thrown away. On someone else's Wi-Fi it hears none of the house's
 * transmitters, and the service places nothing. No GPS (see NearbyScanner).
 *
 * Android stops unfiltered Bluetooth scans while the screen is off, so a
 * locked phone is placed on Wi-Fi alone, or not at all; the service keeps
 * only a confident placement, so a weak listen leaves the last good one.
 */
class HomeRoomWorker(context: Context, params: WorkerParameters) : Worker(context, params) {

    override fun doWork(): Result {
        val ctx = applicationContext
        if (!allowed(ctx)) return Result.success()
        val url = NtfyClientService.API_BASE.trimEnd('/') + "/home-devices/api/locate"
        val cookie = CookieManager.getInstance().getCookie(url)
        if (cookie.isNullOrBlank()) return Result.success()      // never logged in
        val done = CountDownLatch(1)
        var scan: JSONObject? = null
        NearbyScanner(ctx).scan(LISTEN_MS, withFix = false) { scan = it; done.countDown() }
        if (!done.await(LISTEN_MS + 5_000, TimeUnit.MILLISECONDS)) return Result.success()
        val heard = scan ?: return Result.success()
        if ((heard.optJSONArray("ble")?.length() ?: 0) + (heard.optJSONArray("wifi")?.length() ?: 0) == 0) {
            return Result.success()
        }
        val body = JSONObject().put("scan", heard).toString().toRequestBody("application/json".toMediaType())
        try {
            http.newCall(Request.Builder().url(url).header("Cookie", cookie)
                .header("X-Alfred-Background", "room").post(body).build()).execute().use { resp ->
                if (!resp.isSuccessful) AppLog.report(ctx, TAG, "room listen → HTTP ${resp.code}")
            }
        } catch (_: Exception) {
            // Quiet: the next run is fifteen minutes away and says the same.
        }
        return Result.success()
    }

    companion object {
        private const val TAG = "AlfredRoom"
        private const val WORK_NAME = "home-room"
        private const val LISTEN_MS = 2_000L
        private val http = OkHttpClient.Builder().callTimeout(15, TimeUnit.SECONDS).build()

        private fun granted(ctx: Context, p: String) =
            ctx.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

        /** Bluetooth scanning, and location in the background (Wi-Fi results need it). */
        fun allowed(ctx: Context): Boolean {
            val bt = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || granted(ctx, Manifest.permission.BLUETOOTH_SCAN)
            return bt && granted(ctx, Manifest.permission.ACCESS_FINE_LOCATION) &&
                granted(ctx, Manifest.permission.ACCESS_BACKGROUND_LOCATION)
        }

        /** Idempotent (KEEP), like LocationPingWorker: opening the app does not push it out. */
        fun schedule(context: Context) {
            if (!allowed(context)) return
            val request = PeriodicWorkRequestBuilder<HomeRoomWorker>(15, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED).build())
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                WORK_NAME, ExistingPeriodicWorkPolicy.KEEP, request)
        }
    }
}
