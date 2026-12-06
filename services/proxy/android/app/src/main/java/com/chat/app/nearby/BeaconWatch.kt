package com.chat.app.nearby

import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.net.wifi.WifiManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import org.json.JSONArray
import org.json.JSONObject

/**
 * The find card's meter, live: one Bluetooth scan kept open while the card is
 * on screen, and the lost phone's beacon strength handed to the page a few
 * times a second.
 *
 * The card used to take a 1.5 s listen, post it and wait three seconds, so the
 * bar moved every five or so -- too slow to walk toward. Each of those listens
 * was also a new scan, and Android quietly stops answering an app that starts
 * more than five in thirty seconds, which starved the meter of exactly the
 * readings it needed. One scan, left running, avoids both.
 *
 * The house still gets a listen every few seconds for the map ([snapshot]):
 * what this same scan heard lately, without starting another.
 *
 * Only while the chat is in front and the card asks; it stops on its own after
 * [MAX_MS] (a search lasts five minutes) and when the activity pauses.
 */
class BeaconWatch(private val ctx: Context, private val target: Triple<String, Int, Int>,
                  private val deliver: (JSONObject) -> Unit) {

    companion object {
        const val TICK_MS = 250L
        const val MAX_MS = 6 * 60_000L
        private const val HEARD_FOR_MS = 4_000L
    }

    private val main = Handler(Looper.getMainLooper())
    private val heard = HashMap<String, Pair<JSONObject, Long>>()   // addr -> (result, when)
    private val readings = ArrayList<Int>()                          // the beacon, since the last tick
    private var lastBeaconAt = 0L
    private var cb: ScanCallback? = null
    private var startedAt = 0L

    // The compass, for the card's arrow: which way the top of the phone points,
    // degrees from north. The rotation vector fuses the magnetometer with the
    // gyroscope, so it does not swing every time the phone is moved.
    @Volatile private var heading: Double? = null
    private val sensors = ctx.getSystemService(SensorManager::class.java)
    private val compass = object : SensorEventListener {
        private val rot = FloatArray(9)
        private val ori = FloatArray(3)
        override fun onSensorChanged(e: SensorEvent) {
            SensorManager.getRotationMatrixFromVector(rot, e.values)
            SensorManager.getOrientation(rot, ori)
            heading = (Math.toDegrees(ori[0].toDouble()) + 360.0) % 360.0
        }
        override fun onAccuracyChanged(s: Sensor?, a: Int) {}
    }

    private val tick = object : Runnable {
        override fun run() {
            val now = SystemClock.elapsedRealtime()
            if (now - startedAt > MAX_MS) { stop(); return }
            val out = JSONObject()
            synchronized(readings) {
                // The strongest of the tick: a phone's antenna turns with the
                // body, and the weak readings are the body in the way.
                if (readings.isNotEmpty()) out.put("rssi", readings.max()).put("n", readings.size)
                readings.clear()
            }
            if (!out.has("rssi")) out.put("rssi", JSONObject.NULL)
            out.put("since_ms", if (lastBeaconAt == 0L) -1 else now - lastBeaconAt)
            heading?.let { out.put("heading", Math.round(it).toInt()) }
            deliver(out)
            main.postDelayed(this, TICK_MS)
        }
    }

    @SuppressLint("MissingPermission")   // the caller holds the permissions (MainActivity.nearbyPerms)
    fun start(): Boolean {
        val adapter = ctx.getSystemService(BluetoothManager::class.java)?.adapter
        val scanner = (if (adapter != null && adapter.isEnabled) adapter.bluetoothLeScanner else null)
            ?: return false
        try { @Suppress("DEPRECATION") ctx.applicationContext.getSystemService(WifiManager::class.java)?.startScan() } catch (_: Exception) {}
        val c = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) = add(result)
            override fun onBatchScanResults(results: MutableList<ScanResult>) = results.forEach { add(it) }
        }
        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .setReportDelay(0)
            .build()
        val ok = try { scanner.startScan(null, settings, c); true } catch (_: Exception) { false }
        if (!ok) return false
        cb = c
        startedAt = SystemClock.elapsedRealtime()
        sensors?.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)?.let {
            sensors.registerListener(compass, it, SensorManager.SENSOR_DELAY_UI)
        }
        main.postDelayed(tick, TICK_MS)
        return true
    }

    @SuppressLint("MissingPermission")
    fun stop() {
        main.removeCallbacks(tick)
        try { sensors?.unregisterListener(compass) } catch (_: Exception) {}
        heading = null
        val c = cb ?: return
        cb = null
        try {
            ctx.getSystemService(BluetoothManager::class.java)?.adapter?.bluetoothLeScanner?.stopScan(c)
        } catch (_: Exception) {}
    }

    private fun add(r: ScanResult) {
        val addr = r.device?.address ?: return
        val now = SystemClock.elapsedRealtime()
        val o = JSONObject().put("addr", addr).put("rssi", r.rssi)
        r.scanRecord?.deviceName?.let { if (it.isNotBlank()) o.put("name", it) }
        val ib = NearbyScanner.ibeacon(r)
        if (ib != null) {
            o.put("ibeacon", ib)
            if (ib.optString("uuid") == target.first && ib.optInt("major") == target.second
                && ib.optInt("minor") == target.third) {
                synchronized(readings) { readings.add(r.rssi) }
                lastBeaconAt = now
            }
        }
        synchronized(heard) { heard[addr] = o to now }
    }

    /** What this scan heard in the last few seconds, shaped like a NearbyScanner listen. */
    fun snapshot(): JSONObject {
        val now = SystemClock.elapsedRealtime()
        val ble = JSONArray()
        synchronized(heard) {
            heard.entries.removeAll { now - it.value.second > HEARD_FOR_MS }
            heard.values.forEach { ble.put(it.first) }
        }
        val nets = JSONArray()
        try {
            ctx.applicationContext.getSystemService(WifiManager::class.java)?.scanResults?.forEach { w ->
                val ageMs = SystemClock.elapsedRealtime() - w.timestamp / 1000
                @Suppress("DEPRECATION")
                nets.put(JSONObject().put("bssid", w.BSSID).put("ssid", w.SSID ?: "").put("rssi", w.level)
                    .put("age_ms", ageMs))
            }
        } catch (_: SecurityException) {}
        return JSONObject().put("ble", ble).put("wifi", nets).put("bt", "on").put("ms", HEARD_FOR_MS)
    }
}
