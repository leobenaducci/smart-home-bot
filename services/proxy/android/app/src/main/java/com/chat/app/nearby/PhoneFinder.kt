package com.chat.app.nearby

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.webkit.CookieManager
import com.chat.app.AppLog
import com.chat.app.ntfy.NtfyClientService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.nio.ByteBuffer
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * This phone is being looked for, inside the house ("where is Mora's phone?").
 *
 * The portal pushes `phone_find` with a signed search: for as long as it lasts
 * (five minutes) this phone
 *
 *  - broadcasts an iBeacon with the search's minor, so the finder's phone can
 *    show a meter that rises as they walk toward it (home_devices/finder.py
 *    triangulates it from their walk too);
 *  - listens every [EVERY_MS] (the room listen: Bluetooth and Wi-Fi, no GPS)
 *    and posts it to the devices service, which places it on the plan.
 *
 * It runs in the ntfy service's process, which is a foreground service, so it
 * keeps going with the screen off. A locked phone hears no Bluetooth (Android
 * stops unfiltered scans then) and is placed on Wi-Fi alone; the beacon goes
 * out either way, and it is what finds the phone in the last metres.
 *
 * `phone_find_stop`, or the search's end, stops both. Nothing here rings:
 * ringing is its own push, and the finder's page has the button.
 */
object PhoneFinder {
    private const val TAG = "AlfredFind"
    private const val EVERY_MS = 8_000L
    private const val LISTEN_MS = 2_000L
    private const val TX_1M: Byte = -59
    private val http = OkHttpClient.Builder().callTimeout(15, TimeUnit.SECONDS).build()

    @Volatile private var token: String? = null
    @Volatile private var saidNoCookie: String? = null
    private var advertising: AdvertiseCallback? = null

    fun start(ctx: Context, msg: JSONObject) {
        val app = ctx.applicationContext
        val tok = msg.optString("token").ifBlank { return }
        val until = msg.optLong("until", 0L) * 1000
        if (until <= System.currentTimeMillis()) return
        stop(app, null)
        token = tok
        AppLog.report(app, TAG, "search started, until ${msg.optLong("until")}")
        try {
            advertise(app, msg.optString("uuid"), msg.optInt("major"), msg.optInt("minor"))
        } catch (e: Exception) {
            AppLog.report(app, TAG, "beacon not started: ${e.message}")
        }
        Thread({
            while (token == tok && System.currentTimeMillis() < until) {
                listenAndPost(app, tok)
                try { Thread.sleep(EVERY_MS) } catch (_: InterruptedException) { break }
            }
            if (token == tok) stop(app, tok)
        }, "phone-find").apply { isDaemon = true }.start()
    }

    /** [tok] null stops whatever runs; otherwise only that search. */
    fun stop(ctx: Context, tok: String?) {
        if (tok != null && tok != token) return
        val was = token
        token = null
        advertising?.let { cb ->
            try {
                ctx.getSystemService(BluetoothManager::class.java)?.adapter?.bluetoothLeAdvertiser?.stopAdvertising(cb)
            } catch (_: Exception) {}
        }
        advertising = null
        if (was != null) AppLog.log(ctx.applicationContext, TAG, "search stopped")
    }

    private fun granted(ctx: Context, p: String) =
        ctx.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED

    @SuppressLint("MissingPermission")
    private fun advertise(ctx: Context, uuid: String, major: Int, minor: Int) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && !granted(ctx, Manifest.permission.BLUETOOTH_ADVERTISE)) {
            AppLog.report(ctx, TAG, "no Bluetooth-advertise permission (Nearby devices): listening only, no beacon")
            return
        }
        // Each of these used to return in silence, and a search that sent no
        // beacon looked from outside exactly like one that never arrived.
        val adapter = ctx.getSystemService(BluetoothManager::class.java)?.adapter
            ?: return AppLog.report(ctx, TAG, "no Bluetooth on this phone: no beacon")
        if (!adapter.isEnabled) return AppLog.report(ctx, TAG, "Bluetooth is off: no beacon")
        val advertiser = adapter.bluetoothLeAdvertiser
            ?: return AppLog.report(ctx, TAG, "this phone cannot advertise over Bluetooth: no beacon")
        val u = UUID.fromString(uuid)
        // Apple's iBeacon frame, the one NearbyScanner.ibeacon() reads back:
        // 0x02 0x15, UUID, major, minor, strength at one metre.
        val frame = ByteBuffer.allocate(23)
            .put(0x02).put(0x15)
            .putLong(u.mostSignificantBits).putLong(u.leastSignificantBits)
            .putShort(major.toShort()).putShort(minor.toShort())
            .put(TX_1M).array()
        val settings = AdvertiseSettings.Builder()
            .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
            .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
            .setConnectable(false)
            .setTimeout(0)
            .build()
        val data = AdvertiseData.Builder().addManufacturerData(0x004C, frame).build()
        val cb = object : AdvertiseCallback() {
            override fun onStartFailure(errorCode: Int) {
                AppLog.report(ctx, TAG, "beacon failed: $errorCode")
            }
        }
        advertiser.startAdvertising(settings, data, cb)
        advertising = cb
    }

    private fun listenAndPost(ctx: Context, tok: String) {
        val url = NtfyClientService.API_BASE.trimEnd('/') + "/home-devices/api/find/$tok/target"
        val cookie = CookieManager.getInstance().getCookie(url)
        if (cookie.isNullOrBlank()) {
            // Once per search, not every eight seconds.
            if (saidNoCookie != tok) {
                saidNoCookie = tok
                AppLog.report(ctx, TAG, "not signed in to the portal: the search cannot place this phone")
            }
            return
        }
        val done = CountDownLatch(1)
        var scan: JSONObject? = null
        NearbyScanner(ctx).scan(LISTEN_MS, withFix = false, withConnected = true) { scan = it; done.countDown() }
        if (!done.await(LISTEN_MS + 5_000, TimeUnit.MILLISECONDS)) return
        val heard = scan ?: return
        val body = JSONObject().put("scan", heard).toString().toRequestBody("application/json".toMediaType())
        try {
            http.newCall(Request.Builder().url(url).header("Cookie", cookie).post(body).build()).execute().use { resp ->
                if (resp.code == 410 || resp.code == 403) stop(ctx, tok)      // over, or not ours
            }
        } catch (_: Exception) {}
    }
}
