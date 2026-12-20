package com.chat.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings

/**
 * Asking to be left out of battery saving.
 *
 * Every command this app carries out on its own -- ring, find, locate, the
 * family alert -- arrives over the ntfy socket, and a phone that puts the app
 * to sleep closes it. That is what happened on 2026-12-20: a search and a ring
 * for one phone reached the server and the phone heard neither, because the
 * app had been put to sleep. Nothing on the phone had ever asked for the
 * exemption, and nothing told the portal it was missing.
 *
 * So, from the foreground: when the app is not exempt, Android's own "allow
 * Alfred to run in the background?" dialog, at most every [ASK_EVERY_MS] so a
 * "no" is not met with the same question each time the app opens. And the
 * state goes to the portal's app log whenever it changes, so "the phone
 * did not answer" can be read as "this phone is on battery saving".
 */
object BatteryExemption {
    private const val TAG = "AlfredBattery"
    private const val PREFS = "battery_exemption"
    private const val KEY_ASKED = "asked_at"
    private const val KEY_STATE = "last_state"
    private const val ASK_EVERY_MS = 3L * 24 * 3600 * 1000

    fun exempt(ctx: Context): Boolean =
        ctx.getSystemService(PowerManager::class.java)?.isIgnoringBatteryOptimizations(ctx.packageName) ?: true

    /** Report a change of state, and ask when not exempt and not asked lately. */
    @SuppressLint("BatteryLife")   // the household's own app; its job is to be reachable
    fun check(activity: Activity) {
        val ctx = activity.applicationContext
        val prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val ok = exempt(ctx)
        val state = if (ok) "exempt" else "restricted"
        if (prefs.getString(KEY_STATE, null) != state) {
            prefs.edit().putString(KEY_STATE, state).apply()
            AppLog.report(ctx, TAG, if (ok) "battery saving: Alfred is exempt"
                else "battery saving: Alfred is restricted, so it can miss rings and searches")
        }
        if (ok) return
        val now = System.currentTimeMillis()
        if (now - prefs.getLong(KEY_ASKED, 0L) < ASK_EVERY_MS) return
        prefs.edit().putLong(KEY_ASKED, now).apply()
        try {
            activity.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
                .setData(Uri.parse("package:${ctx.packageName}")))
        } catch (e: Exception) {
            // Some builds refuse the direct dialog: the list is the next best place.
            try {
                activity.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            } catch (_: Exception) {
                AppLog.report(ctx, TAG, "could not open the battery setting", e)
            }
        }
    }
}
