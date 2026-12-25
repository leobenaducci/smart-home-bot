package com.chat.app.family

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.chat.app.AppLog
import com.chat.app.R
import com.chat.app.ring.AlarmSound
import com.chat.app.ring.LoudAlert
import com.chat.app.ring.NightQuiet
import org.json.JSONObject

/**
 * A family message, alerted the way an alarm is: the phone vibrates -- through
 * Do Not Disturb and silent mode, on the alarm stream -- until the message is
 * opened or snoozed, and one the sender flagged urgent rings as well, at alarm
 * volume. The same means PhoneRinger uses to be found, without its time limit:
 * this stops when a person has seen it, and not before.
 *
 * One vibration for however many threads are alerting, and one sound for the
 * urgent ones among them; a notification per thread, with Ver and Posponer.
 * At night ([NightQuiet]) only an urgent one does that; the rest is shown.
 * "Seen" arrives from the portal (family_stop) when the thread is opened on
 * any of this person's devices, or is set here when it is opened on this one.
 */
object FamilyAlert {
    data class Alert(val thread: String, val threadName: String, val fromName: String,
                     val text: String, val urgent: Boolean)

    const val CHANNEL = "alfred_family"
    const val EXTRA_THREAD = "family_thread"
    private const val ACTION_SNOOZE = "com.chat.app.family.SNOOZE"
    private const val TAG = "AlfredFamily"
    private const val SNOOZE_MS = 5 * 60_000L

    private val handler = Handler(Looper.getMainLooper())
    private val active = linkedMapOf<String, Alert>()
    /** Threads shown without a sound because it is night. */
    private val hushed = mutableSetOf<String>()
    private val snoozed = mutableMapOf<String, Runnable>()

    fun ensureChannel(ctx: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL, ctx.getString(R.string.family_chat), NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = ctx.getString(R.string.family_channel)
            setSound(null, null)      // this object owns the sound...
            enableVibration(false)    // ...and the vibration
            setBypassDnd(true)        // honoured once the user grants Do Not Disturb access
        })
    }

    private fun notifId(thread: String) = 4000 + (thread.hashCode() and 0x7ffff)

    @Synchronized
    fun start(ctx: Context, a: Alert) {
        ensureChannel(ctx)
        snoozed.remove(a.thread)?.let { handler.removeCallbacks(it) }
        active[a.thread] = a
        AppLog.log(ctx, TAG, "alert ${a.thread}" + if (a.urgent) " (urgent)" else "")
        if (!a.urgent && NightQuiet.now()) {
            hushed += a.thread
            settle(ctx)
            post(ctx, a)
            return
        }
        hushed -= a.thread
        AlarmSound.vibrate(ctx, TAG)
        if (!a.urgent) LoudAlert.hushAtNight(ctx.applicationContext, DUE)
        if (active.values.any { it.urgent }) AlarmSound.ring(ctx, TAG, full = true)
        // From the first one: neither another message nor a re-push puts it off.
        // An alarm: this phone's own timers stop while it sleeps.
        if (!waiting) {
            waiting = true
            LoudAlert.ringLater(ctx.applicationContext, DUE)
        }
        post(ctx, a)
    }

    /** Seen, here or on another of this person's devices. */
    @Synchronized
    fun stop(ctx: Context, thread: String) {
        snoozed.remove(thread)?.let { handler.removeCallbacks(it) }
        if (active.remove(thread) != null) AppLog.log(ctx, TAG, "stopped $thread")
        runCatching { NotificationManagerCompat.from(ctx).cancel(notifId(thread)) }
        settle(ctx)
    }

    /** Quiet for five minutes, then the same alert again, unless it is seen by then. */
    @Synchronized
    fun snooze(ctx: Context, thread: String) {
        if (!snoozeLocally(ctx, thread)) return
        Thread {
            FamilyApi.post("/family-chat/api/snooze", JSONObject().put("thread", thread))
        }.start()
    }

    /**
     * The local half of a snooze, also what a `family_stop` for a snooze does:
     * the portal's echo of this phone's own snooze must not cancel the re-alert
     * scheduled here. False when the thread was not alerting.
     */
    @Synchronized
    fun snoozeLocally(ctx: Context, thread: String): Boolean {
        val a = active.remove(thread) ?: return false
        runCatching { NotificationManagerCompat.from(ctx).cancel(notifId(thread)) }
        settle(ctx)
        val again = Runnable { start(ctx.applicationContext, a) }
        snoozed[thread] = again
        handler.postDelayed(again, SNOOZE_MS)
        AppLog.log(ctx, TAG, "snoozed $thread for 5 min")
        return true
    }

    private fun settle(ctx: Context) {
        hushed.retainAll(active.keys)
        if (hushed.size == active.size) {
            LoudAlert.cancelDue(ctx.applicationContext, DUE)
            LoudAlert.cancelHush(ctx.applicationContext, DUE)
            waiting = false
            AlarmSound.stop(ctx, TAG)
        } else if (active.values.none { it.urgent }) AlarmSound.quiet(ctx, TAG)
    }

    /** The night starts: what is not urgent stops sounding, and stays on screen. */
    @Synchronized
    fun nightFalls(ctx: Context) {
        hushed += active.values.filter { !it.urgent }.map { it.thread }
        settle(ctx)
    }

    /** Vibrating and still not seen after a while: it rings, if this phone asked for that and is silenced. */
    const val DUE = "family-chat"
    private var waiting = false

    @Synchronized
    fun unanswered(ctx: Context) {
        if (active.size > hushed.size && LoudAlert.on(ctx, LoudAlert.FAMILY) && LoudAlert.silenced(ctx))
            AlarmSound.ring(ctx, TAG, full = false)
    }

    private fun post(ctx: Context, a: Alert) {
        val id = notifId(a.thread)
        // Opening is seeing: the family screen stops the alert and tells the portal.
        val open = PendingIntent.getActivity(
            ctx, id, Intent(ctx, FamilyActivity::class.java)
                .putExtra(EXTRA_THREAD, a.thread)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val snooze = PendingIntent.getBroadcast(
            ctx, id, Intent(ctx, ActionReceiver::class.java).setAction(ACTION_SNOOZE)
                .putExtra(EXTRA_THREAD, a.thread),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val title = (if (a.urgent) "‼ " + ctx.getString(R.string.urgent_caps) + " · " else "👪 ") + a.threadName
        val quiet = a.thread in hushed
        if (quiet) NightQuiet.ensureChannel(ctx)
        val n = NotificationCompat.Builder(ctx, if (quiet) NightQuiet.CHANNEL else CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_ntfy)
            .setContentTitle(title)
            .setContentText("${a.fromName}: ${a.text}")
            .setStyle(NotificationCompat.BigTextStyle().bigText("${a.fromName}: ${a.text}"))
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(if (a.urgent) NotificationCompat.CATEGORY_ALARM else NotificationCompat.CATEGORY_MESSAGE)
            .setOngoing(true)
            .setAutoCancel(false)
            .setContentIntent(open)
            .apply { if (a.urgent) setFullScreenIntent(open, true) }
            .addAction(0, ctx.getString(R.string.see), open)
            .addAction(0, ctx.getString(R.string.snooze5), snooze)
            .build()
        runCatching { NotificationManagerCompat.from(ctx).notify(id, n) }
    }

    class ActionReceiver : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val thread = intent.getStringExtra(EXTRA_THREAD) ?: return
            if (intent.action == ACTION_SNOOZE) FamilyAlert.snooze(context.applicationContext, thread)
        }
    }
}
