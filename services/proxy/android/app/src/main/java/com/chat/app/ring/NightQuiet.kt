package com.chat.app.ring

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import com.chat.app.R
import java.util.Calendar

/**
 * Household rule: between [FROM] and [UNTIL], by this phone's clock, only
 * something urgent makes a sound or vibrates. The rest arrives all the same, on
 * a silent channel, and is on screen in the morning.
 *
 * Urgent is an alert the house sent as urgent, a family message its sender
 * flagged, and a call from the family. A phone somebody is looking for still
 * rings: that is a person pressing a button now.
 */
object NightQuiet {
    const val CHANNEL = "alfred_night"
    const val FROM = 22
    const val UNTIL = 7

    fun at(hour: Int): Boolean = hour >= FROM || hour < UNTIL

    fun now(): Boolean = at(Calendar.getInstance().get(Calendar.HOUR_OF_DAY))

    /** When the next night starts: what is ringing then, and is not urgent, goes quiet. */
    fun nextStart(from: Calendar = Calendar.getInstance()): Long = (from.clone() as Calendar).apply {
        set(Calendar.HOUR_OF_DAY, FROM); set(Calendar.MINUTE, 0); set(Calendar.SECOND, 0); set(Calendar.MILLISECOND, 0)
        if (timeInMillis <= from.timeInMillis) add(Calendar.DAY_OF_MONTH, 1)
    }.timeInMillis

    fun ensureChannel(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL, ctx.getString(R.string.ch_night), NotificationManager.IMPORTANCE_LOW).apply {
            setSound(null, null)
            enableVibration(false)
        })
    }
}
