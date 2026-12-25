package com.chat.app.ring

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.chat.app.AppLog
import com.chat.app.R
import com.chat.app.casa.CasaText
import com.chat.app.family.FamilyAlert
import com.chat.app.family.FamilyDirectory

/**
 * The notifications a person chose to hear on a silenced phone, each ringing
 * until it is answered. What is chosen is this phone's own setting ("Este
 * dispositivo"), so one parent's choice does not ring a child's phone.
 *
 * Only while the phone is silenced: with the sound on, the ordinary
 * notification has already been heard.
 */
object LoudAlert {
    const val CHANNEL = "alfred_loud"
    private const val TAG = "AlfredLoud"
    private const val PREFS = "loud"
    const val URGENT = "urgent"
    const val REMINDERS = "reminders"
    const val FAMILY = "family"
    private const val ACTION_STOP = "com.chat.app.ring.LOUD_STOP"
    private const val ACTION_DUE = "com.chat.app.ring.LOUD_DUE"
    private const val ACTION_NIGHT = "com.chat.app.ring.LOUD_NIGHT"
    private const val ACTION_SOUND = "com.chat.app.ring.LOUD_SOUND"
    private const val EXTRA_KEY = "key"
    /** How long a family message waits for an answer before it rings. */
    const val WAIT_MS = 5 * 60_000L

    /** What is ringing, and what to show for it. */
    private val active = mutableSetOf<String>()

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    /** Urgent alerts start on for the parents and off for everybody else: a child's
     *  silenced phone must not ring in class because nobody chose. The rest is asked for. */
    fun on(ctx: Context, what: String) = prefs(ctx).getBoolean(what, what == URGENT && isParent(ctx))

    private fun isParent(ctx: Context) = FamilyDirectory.get(ctx).let { d -> d.people.any { it.login == d.me && it.parents } }
    /** Only what was moved: the rest keeps following its default. */
    fun save(ctx: Context, urgent: Boolean, reminders: Boolean, family: Boolean) {
        val e = prefs(ctx).edit()
        for ((what, v) in listOf(URGENT to urgent, REMINDERS to reminders, FAMILY to family))
            if (v != on(ctx, what)) e.putBoolean(what, v)
        e.apply()
    }

    fun silenced(ctx: Context): Boolean {
        val mode = ctx.getSystemService(AudioManager::class.java)?.ringerMode
        val filter = ctx.getSystemService(NotificationManager::class.java)?.currentInterruptionFilter
        return (mode != null && mode != AudioManager.RINGER_MODE_NORMAL) ||
            (filter != null && filter != NotificationManager.INTERRUPTION_FILTER_ALL &&
                filter != NotificationManager.INTERRUPTION_FILTER_UNKNOWN)
    }

    /** The channel for these: seen through Do Not Disturb; the sound is [AlarmSound]'s. */
    fun ensureChannel(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL, CasaText.t("devices.loud_channel"), NotificationManager.IMPORTANCE_HIGH).apply {
            description = CasaText.t("devices.loud_channel_help")
            setSound(null, null)
            enableVibration(false)
            setBypassDnd(true)
        })
    }

    /** Whether a notification pushed by the house, with these tags, should ring now. */
    fun wanted(ctx: Context, tags: Collection<String>, priority: Int): Boolean =
        chosen(tags, priority, on(ctx, URGENT), on(ctx, REMINDERS), NightQuiet.now()) && silenced(ctx)

    /** A reminder does not ring at night ([NightQuiet]); an urgent alert does. */
    internal fun chosen(tags: Collection<String>, priority: Int, urgent: Boolean, reminders: Boolean, night: Boolean): Boolean =
        (priority >= 4 && urgent) || ("alarm_clock" in tags && reminders && !night)

    /** Not [urgent]: it only vibrates for the first [SoundLater.WAIT_MS], and goes
     *  quiet by itself when the night starts, staying on screen. */
    @Synchronized
    fun ring(ctx: Context, key: String, urgent: Boolean) {
        active += key
        if (!urgent) hushAtNight(ctx, key)
        AppLog.log(ctx, TAG, "ringing for ${key.substringBefore(':')}")
        AlarmSound.vibrate(ctx, key)
        if (urgent) AlarmSound.ring(ctx, key, full = false)
        else wakeIn(ctx, SoundLater.WAIT_MS, broadcast(ctx, ACTION_SOUND, key))
    }

    /** It vibrated and nobody answered it. */
    @Synchronized
    private fun sound(ctx: Context, key: String) {
        if (key in active && !NightQuiet.now()) AlarmSound.ring(ctx, key, full = false)
    }

    @Synchronized
    fun stop(ctx: Context, key: String) {
        cancelDue(ctx, key)
        cancelHush(ctx, key)
        unwake(ctx, broadcast(ctx, ACTION_SOUND, key))
        if (!active.remove(key)) return
        AlarmSound.stop(ctx, key)
        if (!key.startsWith("push:")) NotificationManagerCompat.from(ctx).cancel(key, 0)
    }

    /** Alfred opened: everything of his that was ringing has been answered. */
    @Synchronized
    fun stopPushed(ctx: Context) = active.filter { it.startsWith("push:") }.forEach { stop(ctx, it) }

    fun stopIntent(ctx: Context, key: String): PendingIntent = broadcast(ctx, ACTION_STOP, key)

    private fun broadcast(ctx: Context, action: String, key: String, extras: Intent.() -> Unit = {}) =
        PendingIntent.getBroadcast(ctx, 0,
            Intent(ctx, Receiver::class.java).setAction(action).setData(Uri.fromParts("loud", key, null))
                .putExtra(EXTRA_KEY, key).apply(extras),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    /** Ring for [key] in [WAIT_MS] unless [stop] comes first. An alarm, not a timer: a phone lying still sleeps. */
    fun ringLater(ctx: Context, key: String, title: String = "", text: String = "") {
        wakeIn(ctx, WAIT_MS, broadcast(ctx, ACTION_DUE, key) { putExtra("title", title); putExtra("text", text) })
    }

    internal fun wakeIn(ctx: Context, ms: Long, pi: PendingIntent) =
        wake(ctx, AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + ms, pi)

    internal fun unwake(ctx: Context, pi: PendingIntent) {
        ctx.getSystemService(AlarmManager::class.java)?.cancel(pi)
    }

    /** What is not urgent stops sounding when the night starts. */
    fun hushAtNight(ctx: Context, key: String) =
        wake(ctx, AlarmManager.RTC_WAKEUP, NightQuiet.nextStart(), broadcast(ctx, ACTION_NIGHT, key))

    fun cancelHush(ctx: Context, key: String) {
        ctx.getSystemService(AlarmManager::class.java)?.cancel(broadcast(ctx, ACTION_NIGHT, key))
    }

    private fun wake(ctx: Context, type: Int, at: Long, pi: PendingIntent) {
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return
        val exact = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || am.canScheduleExactAlarms()
        runCatching {
            if (exact) am.setExactAndAllowWhileIdle(type, at, pi)
            else am.setAndAllowWhileIdle(type, at, pi)
        }
    }

    fun cancelDue(ctx: Context, key: String) {
        ctx.getSystemService(AlarmManager::class.java)?.cancel(broadcast(ctx, ACTION_DUE, key))
    }

    /** Ring for something another app showed, with a notification of its own to stop it from. */
    fun ringFor(ctx: Context, key: String, title: String, text: String, open: PendingIntent?, urgent: Boolean) {
        if (!on(ctx, FAMILY) || !silenced(ctx)) return
        ensureChannel(ctx)
        val stop = stopIntent(ctx, key)
        val n = NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_stat_ntfy)
            .setContentTitle(title)
            .setContentText(text)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setAutoCancel(true)
            .setDeleteIntent(stop)
            .setContentIntent(open ?: stop)
            .addAction(0, CasaText.t("devices.loud_silence"), stop)
            .build()
        ring(ctx, key, urgent)
        runCatching { NotificationManagerCompat.from(ctx).notify(key, 0, n) }
    }

    class Receiver : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val ctx = context.applicationContext
            val key = intent.getStringExtra(EXTRA_KEY) ?: return
            when (intent.action) {
                ACTION_STOP -> stop(ctx, key)
                ACTION_SOUND -> sound(ctx, key)
                ACTION_NIGHT -> if (key == FamilyAlert.DUE) FamilyAlert.nightFalls(ctx) else AlarmSound.stop(ctx, key)
                ACTION_DUE -> if (key == FamilyAlert.DUE) FamilyAlert.unanswered(ctx) else FamilyWatch.due(ctx, key,
                    intent.getStringExtra("title").orEmpty(), intent.getStringExtra("text").orEmpty())
            }
        }
    }
}
