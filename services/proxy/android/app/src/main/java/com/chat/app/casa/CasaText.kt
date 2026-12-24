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
        "devices.casa_page_away" to "This opens only at home or over the VPN. It comes back by itself when you are connected.",
        "devices.loud_title" to "Heard on silent, until you answer:",
        "devices.loud_urgent" to "Urgent alerts",
        "devices.loud_reminders" to "Reminders and chores",
        "devices.loud_family" to "Family: calls, and messages unanswered after 5 minutes",
        "devices.loud_pick" to "Add from my contacts",
        "devices.loud_type" to "Add a number",
        "devices.loud_groups" to "WhatsApp groups, separated by commas",
        "devices.loud_bad_number" to "That is not a valid number",
        "devices.loud_no_number" to "(no number)",
        "devices.loud_remove" to "Remove",
        "devices.loud_name" to "Name",
        "devices.loud_number" to "Number",
        "devices.loud_cancel" to "Cancel",
        "devices.loud_add" to "Add",
        "devices.loud_channel" to "Heard on silent",
        "devices.loud_channel_help" to "What you chose to hear while the phone is silenced",
        "devices.loud_silence" to "Silence",
        "devices.loud_calling" to "Is calling you",
        "devices.loud_wrote" to "Wrote a few minutes ago and you have not answered",
        "devices.calls_switch" to "Turn my recorded calls into text",
        "devices.calls_help" to "The Phone app records them. They are sent only at home or over the VPN, and the sound is deleted there once it is text.",
        "devices.calls_denied" to "Without access to audio your calls cannot be turned into text, so this is off again.",
        "devices.loud_access" to "Turn on notification access for {name}",
        "devices.casa_signed_out" to "Open Alfred and sign in first; this screen uses the same session.",
        "devices.casa_open_alfred" to "Open Alfred",
        "devices.casa_offline" to "No connection to the house. Showing what was last seen.",
        "devices.casa_map_failed" to "The map did not load.",
        "devices.casa_retry" to "Try again",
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
        if (cat.isNotEmpty()) return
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
