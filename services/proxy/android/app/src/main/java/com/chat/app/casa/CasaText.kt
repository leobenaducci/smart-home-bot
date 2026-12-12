package com.chat.app.casa

import android.content.Context
import org.json.JSONObject

/**
 * The words on the Casa screen, from the same catalogue the Devices page reads
 * (`i18n/<locale>.json`, served by home-devices), in the member's language.
 * English is built in, so the screen opens with words before the catalogue
 * has ever been fetched, and a key the catalogue lacks falls back to it.
 */
object CasaText {
    private val EN = mapOf(
        "devices.title" to "The House",
        "devices.tab_rooms" to "Rooms",
        "devices.tab_map" to "Map",
        "devices.rooms_none" to "No room",
        "devices.rooms_empty" to "No device has a room yet. Give one a room in the list, or drop it on the plan.",
        "devices.room_on" to "All on",
        "devices.room_off" to "All off",
        "devices.room_failed" to "These did not answer: {names}",
        "devices.state_on" to "On",
        "devices.state_off" to "Off",
        "devices.missing" to "not seen in the last scan",
        "devices.casa_loading" to "Loading the house…",
        "devices.casa_updated" to "Updated {time}",
        "devices.casa_away" to "The devices answer only at home or over the VPN.",
        "devices.casa_signed_out" to "Open Alfred and sign in first; this screen uses the same session.",
        "devices.casa_open_alfred" to "Open Alfred",
        "devices.casa_offline" to "No connection to the house. Showing what was last seen.",
        "devices.casa_failed" to "{name} did not answer",
        "devices.casa_brightness" to "Brightness",
        "devices.casa_white" to "White",
        "devices.casa_warm" to "Warm",
        "devices.casa_neutral" to "Neutral",
        "devices.casa_cool" to "Cool",
        "devices.casa_colour" to "Colour",
        "devices.casa_hold_hint" to "Tap to switch, hold a light to dim it or change its colour.",
    )
    private const val PREFS = "casa"
    @Volatile private var cat: Map<String, String> = emptyMap()

    fun t(key: String, vararg params: Pair<String, String>): String {
        var s = cat[key] ?: EN[key] ?: key
        for ((k, v) in params) s = s.replace("{$k}", v)
        return s
    }

    /** What was fetched last time, so the screen speaks the language at once. */
    fun load(ctx: Context) {
        val raw = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("catalogue", null) ?: return
        cat = parse(raw)
    }

    /** The member's locale from the service, then its catalogue. Network; call off the main thread. */
    fun refresh(ctx: Context): Boolean {
        val locale = CasaApi.get("/api/config").json?.optString("locale")?.takeIf { it.isNotBlank() } ?: return false
        if (locale == "en") {
            cat = emptyMap()
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().remove("catalogue").apply()
            return true
        }
        val a = CasaApi.get("/static/i18n/$locale.json")
        val json = a.json?.takeIf { a.ok } ?: return false
        // Only this screen's part of the catalogue: the whole file is a few
        // hundred kilobytes of every page in the house.
        val mine = JSONObject()
        for (k in json.keys()) if (k.startsWith("devices.")) mine.put(k, json.optString(k))
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("catalogue", mine.toString()).apply()
        cat = parse(mine.toString())
        return true
    }

    private fun parse(raw: String): Map<String, String> = try {
        val o = JSONObject(raw)
        o.keys().asSequence().associateWith { o.optString(it) }
    } catch (e: Exception) {
        emptyMap()
    }
}
