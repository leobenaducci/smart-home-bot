package com.chat.app.nearby

import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.location.Location
import com.google.android.gms.location.CurrentLocationRequest
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.tasks.CancellationTokenSource
import org.json.JSONArray
import org.json.JSONObject

/**
 * One short listen: the Bluetooth devices and Wi-Fi networks this phone hears,
 * with their signal strength. The house turns that into "which room" by
 * comparing it with what was heard in each room before (home-devices'
 * locate.py), and notices a registered tag (a cat's collar) when it is near.
 *
 * Only on request, never in the background, and nothing is connected to:
 * Bluetooth advertisements are received, Wi-Fi scan results are read.
 */
class NearbyScanner(private val ctx: Context) {

    /**
     * GPS kept running between listens. A walk around a room is a listen every
     * few seconds; asking for a fix per listen started the receiver cold each
     * time, and a cold start under open sky takes ten to thirty seconds, so
     * most of a walk carried a fuzzy fix or none. One continuous session, fed
     * by every listen and stopped 20 s after the last, gives each a fresh fix.
     */
    companion object {
        private const val WARM_FOR_MS = 20_000L
        @Volatile private var latest: Location? = null
        private var session: LocationCallback? = null
        private var appCtx: Context? = null
        private val main = Handler(Looper.getMainLooper())
        private val stopper = Runnable {
            val c = session
            val a = appCtx
            if (c != null && a != null) {
                try { LocationServices.getFusedLocationProviderClient(a).removeLocationUpdates(c) } catch (_: Exception) {}
            }
            session = null
        }

        @SuppressLint("MissingPermission")
        fun keepWarm(ctx: Context) {
            main.removeCallbacks(stopper)
            if (session == null) {
                val a = ctx.applicationContext
                val cb = object : LocationCallback() {
                    override fun onLocationResult(r: LocationResult) { r.lastLocation?.let { latest = it } }
                }
                try {
                    LocationServices.getFusedLocationProviderClient(a).requestLocationUpdates(
                        LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 1_000L).build(),
                        cb, Looper.getMainLooper())
                    session = cb
                    appCtx = a
                } catch (_: Exception) {}
            }
            main.postDelayed(stopper, WARM_FOR_MS)
        }

        fun freshest(vararg fixes: Location?): Location? =
            fixes.filterNotNull().maxByOrNull { it.elapsedRealtimeNanos }

        /** Apple's iBeacon frame in the manufacturer data: 0x02 0x15, UUID, major, minor, power. */
        fun ibeacon(r: ScanResult): JSONObject? {
            val d = r.scanRecord?.getManufacturerSpecificData(0x004C) ?: return null
            if (d.size < 23 || d[0] != 0x02.toByte() || d[1] != 0x15.toByte()) return null
            val hex = (2 until 18).joinToString("") { "%02x".format(d[it]) }
            val uuid = "${hex.substring(0, 8)}-${hex.substring(8, 12)}-${hex.substring(12, 16)}-${hex.substring(16, 20)}-${hex.substring(20)}"
            val major = ((d[18].toInt() and 0xff) shl 8) or (d[19].toInt() and 0xff)
            val minor = ((d[20].toInt() and 0xff) shl 8) or (d[21].toInt() and 0xff)
            return JSONObject().put("uuid", uuid).put("major", major).put("minor", minor)
        }
    }

    @SuppressLint("MissingPermission")   // the caller holds the permissions (MainActivity.nearbyPerms)
    /**
     * [withFix] false is the background listen (HomeRoomWorker): no GPS at
     * all -- indoors it says nothing about the room, and a high-accuracy fix
     * every fifteen minutes is the one part of this that costs real battery.
     */
    fun scan(ms: Long, withFix: Boolean = true, withConnected: Boolean = false, done: (JSONObject) -> Unit) {
        val heard = LinkedHashMap<String, JSONObject>()
        // A location fix alongside: outside, GPS tells the patio from the
        // street; inside it is tens of metres off, and its accuracy says so --
        // which is itself a hint of being indoors. Asked once per listen, never
        // in the background; whatever has arrived when the listen ends is sent.
        var fix: Location? = null
        if (withFix) keepWarm(ctx)
        val cancel = CancellationTokenSource()
        if (withFix) try {
            val fused = LocationServices.getFusedLocationProviderClient(ctx)
            fused.lastLocation.addOnSuccessListener { l -> if (l != null && fix == null) fix = l }
            fused.getCurrentLocation(
                CurrentLocationRequest.Builder()
                    .setPriority(Priority.PRIORITY_HIGH_ACCURACY)
                    .setMaxUpdateAgeMillis(5_000)
                    .setDurationMillis(ms + 1_000)
                    .build(),
                cancel.token,
            ).addOnSuccessListener { l -> if (l != null) fix = l }
        } catch (_: Exception) {}
        val adapter = ctx.getSystemService(BluetoothManager::class.java)?.adapter
        val scanner = if (adapter != null && adapter.isEnabled) adapter.bluetoothLeScanner else null
        val wifi = ctx.applicationContext.getSystemService(WifiManager::class.java)
        // Android throttles this (about four in two minutes) and otherwise
        // hands back the last results, which can be from the previous room.
        // Each result goes out with its age, and the house drops the stale ones.
        try { @Suppress("DEPRECATION") wifi?.startScan() } catch (_: Exception) {}

        fun add(r: ScanResult) {
            val addr = r.device?.address ?: return
            val prev = heard[addr]
            if (prev != null && prev.optInt("rssi", -999) >= r.rssi) return
            val o = JSONObject().put("addr", addr).put("rssi", r.rssi)
            r.scanRecord?.deviceName?.let { if (it.isNotBlank()) o.put("name", it) }
            ibeacon(r)?.let { o.put("ibeacon", it) }
            heard[addr] = o
        }

        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) = add(result)
            override fun onBatchScanResults(results: MutableList<ScanResult>) = results.forEach { add(it) }
        }
        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .setReportDelay(0)
            .build()
        val started = try { scanner?.startScan(null, settings, cb); scanner != null } catch (_: Exception) { false }

        Handler(Looper.getMainLooper()).postDelayed({
            if (started) try { scanner?.stopScan(cb) } catch (_: Exception) {}
            val out = JSONObject()
            out.put("ble", JSONArray(heard.values.toList()))
            val nets = JSONArray()
            try {
                wifi?.scanResults?.forEach { w ->
                    @Suppress("DEPRECATION")
                    // ScanResult.timestamp is microseconds since boot.
                    val ageMs = SystemClock.elapsedRealtime() - w.timestamp / 1000
                    nets.put(JSONObject().put("bssid", w.BSSID).put("ssid", w.SSID ?: "").put("rssi", w.level)
                        .put("age_ms", ageMs))
                }
            } catch (_: SecurityException) {}
            // [withConnected]: the access point this phone is connected to, read without a scan:
            // live even on a locked phone, which gets no Bluetooth and only the
            // throttled, stale scan results -- a lost phone in a drawer answered
            // a whole search with nothing the house could place (2026-12-06).
            // It replaces a scan's older copy of the same access point.
            // Only while this phone is being looked for (PhoneFinder): the
            // household asked for it when it is required, not on every listen.
            if (withConnected) try {
                @Suppress("DEPRECATION") val info = wifi?.connectionInfo
                val bssid = info?.bssid
                if (info != null && bssid != null && bssid != "02:00:00:00:00:00" && info.rssi > -127) {
                    for (i in nets.length() - 1 downTo 0) {
                        if (nets.optJSONObject(i)?.optString("bssid").equals(bssid, ignoreCase = true)) nets.remove(i)
                    }
                    nets.put(JSONObject().put("bssid", bssid).put("ssid", (info.ssid ?: "").trim('"'))
                        .put("rssi", info.rssi).put("age_ms", 0).put("connected", true))
                }
            } catch (_: Exception) {}
            out.put("wifi", nets)
            cancel.cancel()
            (if (withFix) freshest(fix, latest) else null)?.let { l ->
                val ageMs = (SystemClock.elapsedRealtimeNanos() - l.elapsedRealtimeNanos) / 1_000_000
                out.put("gps", JSONObject().put("lat", l.latitude).put("lon", l.longitude)
                    .put("acc", l.accuracy.toDouble()).put("age_ms", ageMs))
            }
            out.put("bt", if (scanner == null) "off" else "on")
            out.put("ms", ms)
            done(out)
        }, ms)
    }
}
