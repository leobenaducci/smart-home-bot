package com.chat.app.casa

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import com.chat.app.MainActivity
import com.chat.app.R
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/**
 * Casa: the house's lights and devices, a card a room and a tile a device --
 * the everyday screen a lights app gives, on the house's own device service
 * instead of each maker's cloud. Tap a tile to switch it; hold a light to dim
 * it or change its colour; each room has one switch for all its lights.
 *
 * Its own launcher entry, like Familia Chat, and built the same way: one
 * screen in code, no layouts and no libraries, the session the Alfred app
 * already holds. What was last seen is kept on the phone, so it opens at once
 * and still shows the house when the network does not.
 *
 * Light or dark follows the phone.
 */
class CasaActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newFixedThreadPool(4)
    private lateinit var status: TextView
    private lateinit var body: LinearLayout
    private var devices: List<JSONObject> = emptyList()
    /** Devices with a command in flight: a refresh must not paint over them. */
    private val busy = mutableSetOf<String>()
    private var visible = false
    private var signedOut = false

    private var dark = false
    private var bg = 0; private var card = 0; private var ink = 0; private var muted = 0
    private var line = 0; private var wall = 0; private var plaster = 0

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun t(key: String, vararg p: Pair<String, String>) = CasaText.t(key, *p)

    private fun round(fill: Int, radius: Int, stroke: Int? = null) = GradientDrawable().apply {
        setColor(fill)
        cornerRadius = dp(radius).toFloat()
        if (stroke != null) setStroke(dp(1), stroke)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        dark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        wall = getColor(R.color.wall)
        plaster = getColor(R.color.plaster)
        if (dark) {
            bg = 0xFF151514.toInt(); card = 0xFF1F1F1D.toInt(); ink = 0xFFECEBE8.toInt()
            muted = 0xFF9A9893.toInt(); line = 0xFF33322F.toInt()
        } else {
            bg = plaster; card = getColor(R.color.family_card); ink = getColor(R.color.family_ink)
            muted = getColor(R.color.family_muted); line = getColor(R.color.family_line)
        }
        window.statusBarColor = wall
        window.navigationBarColor = bg
        window.decorView.setBackgroundColor(bg)
        CasaText.load(this)
        title = "Casa"

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(bg) }
        status = TextView(this).apply { textSize = 13f; setTextColor(plaster); alpha = 0.8f }
        val refresh = TextView(this).apply {
            text = "↻"; textSize = 22f; setTextColor(plaster); gravity = Gravity.CENTER
            contentDescription = "↻"
            setPadding(dp(12), dp(4), dp(4), dp(4))
            setOnClickListener { load(force = true) }
        }
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(wall)
            setPadding(dp(18), dp(14), dp(14), dp(14))
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                addView(TextView(context).apply {
                    text = "Casa"; textSize = 21f; setTextColor(plaster)
                    setTypeface(typeface, Typeface.BOLD)
                })
                addView(status)
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            addView(refresh)
        })
        body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12), dp(12), dp(12), dp(24))
        }
        // Rooms or plan. The plan is the Devices page's own map, embedded:
        // drawing, editing and dragging live there, and a second copy of
        // them here would be one to drift.
        tabs = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(bg)
            setPadding(dp(12), dp(10), dp(12), 0)
        }
        root.addView(tabs)
        rooms = ScrollView(this).apply { isFillViewport = true; addView(body) }
        val stage = FrameLayout(this)
        stage.addView(rooms, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT))
        planHost = stage
        root.addView(stage, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        setContentView(root)
        showPlan(getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean("plan", false))

        readCache()
        status.text = t("devices.casa_loading")
        render()
        io.execute { if (CasaText.refresh(applicationContext)) main.post { render(); paintTabs() } }
    }

    private lateinit var tabs: LinearLayout
    private lateinit var rooms: ScrollView
    private lateinit var planHost: FrameLayout
    private var plan: WebView? = null
    private var planShown = false

    private fun paintTabs() {
        tabs.removeAllViews()
        for ((label, isPlan) in listOf(t("devices.tab_rooms") to false, t("devices.tab_map") to true)) {
            val on = isPlan == planShown
            tabs.addView(TextView(this).apply {
                text = label; textSize = 14f; gravity = Gravity.CENTER
                setTypeface(typeface, Typeface.BOLD)
                setTextColor(if (on) bg else ink)
                background = if (on) round(ink, 18) else round(Color.TRANSPARENT, 18, line)
                setPadding(dp(16), dp(8), dp(16), dp(8))
                setOnClickListener { if (!on) showPlan(isPlan) }
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginEnd = dp(8) })
        }
    }

    private fun showPlan(show: Boolean) {
        planShown = show
        getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean("plan", show).apply()
        if (show && plan == null) {
            plan = WebView(this).apply {
                setBackgroundColor(bg)
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                val home = android.net.Uri.parse(CasaApi.url("/")).host
                webViewClient = object : WebViewClient() {
                    // The plan stays the plan: nothing in it navigates away.
                    override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) =
                        r.url.host != home
                }
                loadUrl(CasaApi.url("/?embed=1&theme=${if (dark) "dark" else "light"}#map"))
            }
            planHost.addView(plan, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT))
        }
        plan?.visibility = if (show) View.VISIBLE else View.GONE
        rooms.visibility = if (show) View.GONE else View.VISIBLE
        paintTabs()
        if (!show && ::body.isInitialized) load(force = true)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (planShown) showPlan(false) else super.onBackPressed()
    }

    override fun onResume() {
        super.onResume()
        visible = true
        load(force = true)
        main.postDelayed(tick, POLL_MS)
    }

    override fun onPause() {
        super.onPause()
        visible = false
        main.removeCallbacks(tick)
    }

    override fun onDestroy() {
        plan?.destroy()
        super.onDestroy()
        io.shutdownNow()
    }

    /** Every few seconds while the screen is in front: a light switched at the wall shows here. */
    private val tick = object : Runnable {
        override fun run() {
            if (!visible) return
            if (busy.isEmpty() && !planShown) load(force = false)
            main.postDelayed(this, POLL_MS)
        }
    }

    // --- the list -----------------------------------------------------------

    private fun readCache() {
        val raw = getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("devices", null) ?: return
        devices = parse(raw)
    }

    private fun parse(raw: String): List<JSONObject> = try {
        val arr = JSONObject(raw).optJSONArray("devices") ?: JSONArray()
        (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
    } catch (e: Exception) {
        emptyList()
    }

    private fun load(force: Boolean) {
        io.execute {
            val a = CasaApi.get("/api/devices")
            main.post {
                if (isFinishing) return@post
                if (!force && busy.isNotEmpty()) return@post
                signedOut = a.signedOut
                when {
                    a.ok -> {
                        devices = parse(a.json.toString())
                        getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                            .putString("devices", a.json.toString()).apply()
                        status.text = t("devices.casa_updated",
                            "time" to SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date()))
                    }
                    a.signedOut -> status.text = t("devices.casa_signed_out")
                    a.away -> status.text = t("devices.casa_away")
                    else -> status.text = t("devices.casa_offline")
                }
                render()
            }
        }
    }

    private fun render() {
        body.removeAllViews()
        if (signedOut) {
            body.addView(message(t("devices.casa_signed_out")))
            body.addView(TextView(this).apply {
                text = t("devices.casa_open_alfred"); textSize = 15f; setTextColor(plaster)
                setTypeface(typeface, Typeface.BOLD); gravity = Gravity.CENTER
                background = round(wall, 22)
                setPadding(dp(20), dp(12), dp(20), dp(12))
                setOnClickListener {
                    startActivity(Intent(context, MainActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { gravity = Gravity.CENTER_HORIZONTAL })
            return
        }
        val active = devices.filter { it.optString("status") == "active" }
        if (active.isEmpty()) {
            if (devices.isNotEmpty()) body.addView(message(t("devices.rooms_empty")))
            return
        }
        body.addView(TextView(this).apply {
            text = t("devices.casa_hold_hint"); textSize = 12f; setTextColor(muted)
            setPadding(dp(4), 0, dp(4), dp(10))
        })
        val byRoom = active.groupBy { it.optString("room").trim() }
        val rooms = byRoom.keys.filter { it.isNotEmpty() }.sortedWith(String.CASE_INSENSITIVE_ORDER)
        for (room in rooms) body.addView(roomCard(room, sortIn(byRoom.getValue(room))))
        byRoom[""]?.let { body.addView(roomCard("", sortIn(it))) }
    }

    private fun sortIn(list: List<JSONObject>) = list.sortedWith(
        compareBy<JSONObject> { if (it.optString("kind") == "light") 0 else 1 }
            .thenBy(String.CASE_INSENSITIVE_ORDER) { it.optString("name") })

    private fun message(text: String) = TextView(this).apply {
        this.text = text; textSize = 15f; setTextColor(muted); gravity = Gravity.CENTER
        setPadding(dp(16), dp(48), dp(16), dp(16))
    }

    // --- a room -------------------------------------------------------------

    private fun roomCard(room: String, list: List<JSONObject>): View {
        val cardView = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = round(card, 16, line)
            setPadding(dp(12), dp(12), dp(12), dp(12))
        }
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(4), 0, 0, dp(10))
        }
        head.addView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(TextView(context).apply {
                text = room.ifEmpty { t("devices.rooms_none") }
                textSize = 17f; setTextColor(ink); setTypeface(typeface, Typeface.BOLD)
            })
            roomReading(list)?.let { r ->
                addView(TextView(context).apply { text = r; textSize = 13f; setTextColor(muted) })
            }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))

        // One switch for the room's lights: off when any is on, otherwise on.
        val lights = list.filter { isLight(it) && canToggle(it) }
        if (room.isNotEmpty() && lights.isNotEmpty()) {
            val anyOn = lights.any { isOn(it) }
            head.addView(TextView(this).apply {
                text = if (anyOn) t("devices.room_off") else t("devices.room_on")
                textSize = 14f; setTypeface(typeface, Typeface.BOLD)
                setTextColor(if (anyOn) INK_ON else ink)
                background = if (anyOn) round(LIT, 18) else round(Color.TRANSPARENT, 18, line)
                setPadding(dp(14), dp(8), dp(14), dp(8))
                setOnClickListener { switchRoom(lights, if (anyOn) "off" else "on") }
            })
        }
        cardView.addView(head)

        val cols = columns()
        list.chunked(cols).forEachIndexed { i, chunk ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            for (j in 0 until cols) {
                val lp = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f).apply {
                    if (j > 0) marginStart = dp(8)
                }
                row.addView(chunk.getOrNull(j)?.let { tile(it) } ?: View(this), lp)
            }
            cardView.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { if (i > 0) topMargin = dp(8) })
        }
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(cardView)
            setPadding(0, 0, 0, dp(12))
        }
    }

    private fun columns(): Int {
        val widthDp = resources.configuration.screenWidthDp
        return ((widthDp - 48) / 104).coerceIn(2, 6)
    }

    /** The room's temperature and humidity: the average of what reports one. */
    private fun roomReading(list: List<JSONObject>): String? {
        fun avg(key: String): Int? {
            val v = list.mapNotNull { d ->
                d.optJSONObject("readings")?.optJSONObject(key)?.takeIf { it.has("value") }?.optDouble("value")
            }.filter { !it.isNaN() }
            return if (v.isEmpty()) null else v.average().roundToInt()
        }
        val parts = listOfNotNull(avg("temperature")?.let { "🌡️ $it°" }, avg("humidity")?.let { "💧 $it%" })
        return if (parts.isEmpty()) null else parts.joinToString("   ")
    }

    // --- a device -----------------------------------------------------------

    private fun actions(d: JSONObject): Set<String> {
        val a = d.optJSONArray("actions") ?: return emptySet()
        return (0 until a.length()).map { a.optString(it) }.toSet()
    }
    private fun missing(d: JSONObject) = d.optBoolean("missing")
    private fun canToggle(d: JSONObject) = !missing(d) && "toggle" in actions(d)
    private fun isLight(d: JSONObject) = d.optString("kind") == "light"
    private fun primary(d: JSONObject) = d.optJSONObject("primary_state")
    private fun isOn(d: JSONObject) = primary(d)?.optString("state") in ON
    private fun attrs(d: JSONObject) = primary(d)?.optJSONObject("attributes")

    private fun brightnessPct(d: JSONObject): Int? {
        val a = attrs(d) ?: return null
        // Present-but-null is what an off Home Assistant light reports, and
        // what a tap's optimistic "on" leaves until the next poll: optDouble
        // reads it as NaN, and NaN.roundToInt() throws -- that crashed the app.
        val raw = a.optDouble("brightness")
        if (raw.isNaN()) return null
        return (raw / 2.55).roundToInt().coerceIn(1, 100)
    }

    private fun stateText(d: JSONObject): String {
        if (missing(d)) return t("devices.missing")
        val kind = d.optString("kind")
        val st = primary(d)?.optString("state").orEmpty()
        if (kind in SWITCHED) {
            if (st in ON) return brightnessPct(d)?.let { "$it%" } ?: t("devices.state_on")
            if (st == "off") return t("devices.state_off")
        }
        val r = d.optJSONObject("readings")
        val reading = listOfNotNull(
            r?.optJSONObject("temperature")?.optDouble("value")?.takeIf { !it.isNaN() }?.let { "${it.roundToInt()}°" },
            r?.optJSONObject("humidity")?.optDouble("value")?.takeIf { !it.isNaN() }?.let { "${it.roundToInt()}%" },
        ).joinToString(" · ")
        if (reading.isNotEmpty()) return reading
        val unit = attrs(d)?.optString("unit_of_measurement").orEmpty()
        return if (unit.isNotEmpty()) "$st $unit" else st
    }

    /** What a lit tile is painted: the bulb's own colour when it has one, else warm light. */
    private fun litColour(d: JSONObject): Int {
        val a = attrs(d) ?: return LIT
        a.optJSONArray("rgb_color")?.let { rgb ->
            if (rgb.length() == 3) {
                // Halfway to white, so the name on it stays readable in any colour.
                val (r, g, b) = (0..2).map { (rgb.optInt(it) + 255) / 2 }
                return Color.rgb(r, g, b)
            }
        }
        // Null (NaN here) for the same reason as brightness, and blend() rounds.
        val kelvin = a.optDouble("color_temp_kelvin")
        if (!kelvin.isNaN()) {
            val k = ((kelvin - 2200) / (6500 - 2200)).coerceIn(0.0, 1.0)
            return blend(LIT, COOL, k.toFloat())
        }
        return LIT
    }

    private fun blend(a: Int, b: Int, f: Float): Int = Color.rgb(
        (Color.red(a) + (Color.red(b) - Color.red(a)) * f).roundToInt(),
        (Color.green(a) + (Color.green(b) - Color.green(a)) * f).roundToInt(),
        (Color.blue(a) + (Color.blue(b) - Color.blue(a)) * f).roundToInt())

    private fun tile(d: JSONObject): View {
        val on = isOn(d) && !missing(d)
        val acts = actions(d)
        val fill = if (on) litColour(d) else bg
        val textInk = if (on) INK_ON else ink
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            minimumHeight = dp(96)
            setPadding(dp(10), dp(10), dp(10), dp(10))
            background = round(fill, 14, if (on) fill else line)
            if (missing(d) || d.optString("id") in busy) alpha = 0.55f
            addView(TextView(context).apply {
                text = d.optString("icon").ifEmpty { ICONS[d.optString("kind")] ?: ICONS.getValue("other") }
                textSize = 24f
            })
            addView(TextView(context).apply {
                text = d.optString("name"); textSize = 14f; setTextColor(textInk)
                setTypeface(typeface, Typeface.BOLD); maxLines = 2; ellipsize = TextUtils.TruncateAt.END
                setPadding(0, dp(6), 0, 0)
            })
            addView(TextView(context).apply {
                text = stateText(d); textSize = 12f; maxLines = 1; ellipsize = TextUtils.TruncateAt.END
                setTextColor(if (on) INK_ON_MUTED else muted)
            })
            contentDescription = d.optString("name") + ", " + stateText(d)
            if (canToggle(d)) setOnClickListener { act(d, if (isOn(d)) "off" else "on") }
            if (!missing(d) && acts.any { it in DIMMABLE }) setOnLongClickListener { controls(d); true }
        }
    }

    // --- commands -----------------------------------------------------------

    /**
     * Switch a device. The tile changes at once and is put right by the
     * service's answer, so a tap feels like a switch and a refusal still shows.
     */
    private fun act(d: JSONObject, action: String, value: Any? = null, rgb: List<Int>? = null,
                    done: ((Boolean) -> Unit)? = null) {
        val id = d.optString("id")
        busy += id
        if (action == "on" || action == "off") {
            primary(d)?.put("state", action) ?: d.put("primary_state", JSONObject().put("state", action))
        }
        if (done == null) render()
        val body = JSONObject().put("action", action)
        if (value != null) body.put("value", value)
        if (rgb != null) body.put("rgb", JSONArray(rgb))
        io.execute {
            val a = CasaApi.post("/api/devices/${android.net.Uri.encode(id)}/action", body)
            main.post {
                busy -= id
                val fresh = a.json?.optJSONObject("device")
                if (a.ok && fresh != null) devices = devices.map { if (it.optString("id") == id) fresh else it }
                if (done != null) done(a.ok) else {
                    if (!a.ok) {
                        Toast.makeText(this, failText(d, a), Toast.LENGTH_SHORT).show()
                        load(force = true)
                    }
                    render()
                }
            }
        }
    }

    private fun failText(d: JSONObject, a: CasaApi.Answer) = when {
        a.signedOut -> t("devices.casa_signed_out")
        a.away -> t("devices.casa_away")
        else -> t("devices.casa_failed", "name" to d.optString("name")) +
            (if (a.error.isNotEmpty()) ": ${a.error}" else "")
    }

    /** Every light in a room, together; the ones that did not answer are named. */
    private fun switchRoom(lights: List<JSONObject>, action: String) {
        val failed = mutableListOf<String>()
        var left = lights.size
        for (d in lights) act(d, action, done = { ok ->
            if (!ok) failed += d.optString("name")
            left -= 1
            if (left == 0) {
                if (failed.isNotEmpty()) {
                    Toast.makeText(this, t("devices.room_failed", "names" to failed.joinToString(", ")),
                        Toast.LENGTH_LONG).show()
                    load(force = true)
                }
                render()
            }
        })
        render()
    }

    /** Hold a light: its brightness, its white, its colour. */
    private fun controls(d: JSONObject) {
        val acts = actions(d)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(22), dp(8), dp(22), dp(8))
        }
        fun label(text: String) = TextView(this).apply {
            this.text = text; textSize = 13f; setTextColor(muted); setPadding(0, dp(14), 0, dp(6))
        }
        if ("brightness" in acts) {
            box.addView(label(t("devices.casa_brightness")))
            val pct = TextView(this).apply { textSize = 13f; setTextColor(ink) }
            val bar = SeekBar(this).apply {
                max = 99
                progress = ((if (isOn(d)) brightnessPct(d) else null) ?: 100) - 1
                pct.text = "${progress + 1}%"
                setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(s: SeekBar, p: Int, fromUser: Boolean) { pct.text = "${p + 1}%" }
                    override fun onStartTrackingTouch(s: SeekBar) {}
                    override fun onStopTrackingTouch(s: SeekBar) {
                        act(d, "brightness", value = s.progress + 1)
                    }
                })
            }
            box.addView(LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
                addView(bar, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                addView(pct, LinearLayout.LayoutParams(dp(44), ViewGroup.LayoutParams.WRAP_CONTENT))
            })
        }
        if ("temperature" in acts) {
            box.addView(label(t("devices.casa_white")))
            box.addView(swatchRow(listOf(
                Triple(t("devices.casa_warm"), 0xFFFFC46B.toInt(), 2700),
                Triple(t("devices.casa_neutral"), 0xFFFFE9C4.toInt(), 4000),
                Triple(t("devices.casa_cool"), 0xFFE6EEFF.toInt(), 6500),
            )) { k -> act(d, "temperature", value = k) })
        }
        if ("color" in acts) {
            box.addView(label(t("devices.casa_colour")))
            box.addView(swatchRow(COLOURS.map { Triple("", it, it) }) { c ->
                act(d, "color", rgb = listOf(Color.red(c), Color.green(c), Color.blue(c)))
            })
        }
        val style = if (dark) android.R.style.Theme_DeviceDefault_Dialog_Alert
                    else android.R.style.Theme_DeviceDefault_Light_Dialog_Alert
        val dlg = AlertDialog.Builder(this, style)
            .setTitle(d.optString("name"))
            .setView(box)
            .setPositiveButton(if (isOn(d)) t("devices.state_off") else t("devices.state_on")) { _, _ ->
                act(d, if (isOn(d)) "off" else "on")
            }
            .setNegativeButton("✕", null)
            .create()
        if (!canToggle(d)) dlg.setOnShowListener { dlg.getButton(AlertDialog.BUTTON_POSITIVE)?.visibility = View.GONE }
        dlg.show()
    }

    private fun swatchRow(items: List<Triple<String, Int, Int>>, pick: (Int) -> Unit) =
        LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            items.forEachIndexed { i, (name, colour, value) ->
                addView(TextView(context).apply {
                    text = name; textSize = 12f; gravity = Gravity.CENTER; setTextColor(INK_ON)
                    background = round(colour, 18, line)
                    contentDescription = name.ifEmpty { "#%06X".format(colour and 0xFFFFFF) }
                    setOnClickListener { pick(value) }
                }, LinearLayout.LayoutParams(0, dp(40), 1f).apply { if (i > 0) marginStart = dp(8) })
            }
        }

    companion object {
        private const val PREFS = "casa"
        private const val POLL_MS = 5000L
        /** What app.js counts as on (home-devices `static/app.js`, `ON`). */
        private val ON = setOf("on", "open", "playing", "heat", "cool", "auto", "cleaning",
            "heat_cool", "dry", "fan_only")
        private val SWITCHED = setOf("light", "switch", "plug", "fan")
        private val DIMMABLE = setOf("brightness", "temperature", "color")
        private val ICONS = mapOf("light" to "💡", "switch" to "🔌", "plug" to "🔌", "fan" to "🌀",
            "cover" to "🪟", "climate" to "🌡️", "lock" to "🔒", "media" to "📺", "vacuum" to "🧹",
            "sensor" to "📟", "binary_sensor" to "🚪", "button" to "🔘", "camera" to "📷",
            "repeater" to "📶", "other" to "❔")
        private const val LIT = 0xFFF3C94A.toInt()
        private const val COOL = 0xFFE6EEFF.toInt()
        private const val INK_ON = 0xFF1D1D1B.toInt()
        private const val INK_ON_MUTED = 0xFF4A3D0F.toInt()
        private val COLOURS = listOf(0xFFFF3B30.toInt(), 0xFFFF9500.toInt(), 0xFFFFCC00.toInt(),
            0xFF34C759.toInt(), 0xFF007AFF.toInt(), 0xFFAF52DE.toInt(), 0xFFFF2D92.toInt())
    }
}
