package com.chat.app.ring

import android.app.KeyguardManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.net.Uri
import android.os.PowerManager
import com.chat.app.AppLog
import com.chat.app.R
import com.chat.app.ntfy.AlertNotification

/**
 * Household rule: a reminder, or anything else that is not urgent, vibrates
 * first. Only if nobody has seen it [WAIT_MS] later does it make its sound.
 *
 * The first post is on [CHANNEL], which has no sound; the second puts the same
 * notification on the ordinary channel, so the sound is the one the person
 * chose for it, and silent mode and Do Not Disturb still decide. Seen is: gone
 * from the screen, a button pressed, Alfred opened, or the phone unlocked and
 * in use when the time is up -- it was shown in front of them.
 */
object SoundLater {
    const val CHANNEL = "alfred_first"
    const val WAIT_MS = 10_000L
    private const val EXTRA_ID = "id"
    private const val EXTRA_TITLE = "title"
    private const val EXTRA_BODY = "body"
    private const val EXTRA_CLICK = "click"
    private const val EXTRA_ACTIONS = "actions"
    private const val EXTRA_KEEP = "keep"

    private val waiting = mutableSetOf<Int>()

    internal fun sounds(shown: Boolean, inUse: Boolean, night: Boolean) = shown && !inUse && !night

    fun ensureChannel(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL, ctx.getString(R.string.ch_first), NotificationManager.IMPORTANCE_HIGH).apply {
            setSound(null, null as AudioAttributes?)
            enableVibration(true)
            vibrationPattern = longArrayOf(0, 400, 200, 400)
        })
    }

    /** Somebody who turned the ordinary notifications down does not get a vibration instead. */
    fun applies(ctx: Context): Boolean {
        val ch = ctx.getSystemService(NotificationManager::class.java)
            ?.getNotificationChannel(AlertNotification.CHANNEL_MESSAGES) ?: return true
        return ch.importance >= NotificationManager.IMPORTANCE_DEFAULT
    }

    @Synchronized
    fun schedule(ctx: Context, id: Int, title: String, body: String, click: String, actions: String?, keep: Boolean) {
        waiting += id
        LoudAlert.wakeIn(ctx, WAIT_MS, pending(ctx, id) {
            putExtra(EXTRA_ID, id); putExtra(EXTRA_TITLE, title); putExtra(EXTRA_BODY, body)
            putExtra(EXTRA_CLICK, click); putExtra(EXTRA_ACTIONS, actions); putExtra(EXTRA_KEEP, keep)
        })
    }

    @Synchronized
    fun seen(ctx: Context, id: Int) {
        waiting.remove(id)
        LoudAlert.unwake(ctx, pending(ctx, id))
    }

    /** Alfred opened. */
    @Synchronized
    fun seenAll(ctx: Context) = waiting.toList().forEach { seen(ctx, it) }

    private fun pending(ctx: Context, id: Int, extras: Intent.() -> Unit = {}) =
        PendingIntent.getBroadcast(ctx, 0,
            Intent(ctx, Receiver::class.java).setData(Uri.fromParts("later", "$id", null)).apply(extras),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    private fun inUse(ctx: Context) =
        ctx.getSystemService(PowerManager::class.java)?.isInteractive == true &&
            ctx.getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == false

    class Receiver : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val ctx = context.applicationContext
            val id = intent.getIntExtra(EXTRA_ID, 0)
            synchronized(SoundLater) { waiting.remove(id) }
            val shown = runCatching {
                ctx.getSystemService(NotificationManager::class.java).activeNotifications.any { it.id == id && it.tag == null }
            }.getOrDefault(false)
            val used = inUse(ctx)
            val sound = sounds(shown, used, NightQuiet.now())
            AppLog.log(ctx, "AlfredFirst", "after the vibration: sound=$sound shown=$shown inUse=$used")
            if (sound) AlertNotification.post(ctx, id,
                intent.getStringExtra(EXTRA_TITLE).orEmpty(), intent.getStringExtra(EXTRA_BODY).orEmpty(),
                intent.getStringExtra(EXTRA_CLICK).orEmpty(), intent.getStringExtra(EXTRA_ACTIONS),
                keep = intent.getBooleanExtra(EXTRA_KEEP, false), unseen = true)
        }
    }
}
