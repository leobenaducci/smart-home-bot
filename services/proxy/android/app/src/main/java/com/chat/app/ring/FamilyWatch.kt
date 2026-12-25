package com.chat.app.ring

import android.app.Notification
import android.content.Context
import android.os.Build
import android.os.Bundle
import android.service.notification.StatusBarNotification
import com.chat.app.casa.CasaText

/**
 * Family messages on WhatsApp and family calls, seen through the notifications
 * the phone shows. A message rings when its notification is still there after
 * [LoudAlert.WAIT_MS]: reading or answering it, on any device, takes it away. A
 * call rings while it is ringing.
 *
 * Nothing leaves the phone: this looks at who wrote, never sends or stores it.
 */
object FamilyWatch {
    private val WHATSAPP = setOf("com.whatsapp", "com.whatsapp.w4b")
    /** Notifications of the family on screen now: ours to follow -> what opens them. */
    private val showing = mutableMapOf<String, android.app.PendingIntent?>()
    private val calls = mutableSetOf<String>()
    /** Rung already -> the message it rang for; only a newer one rings again. */
    private val rung = mutableMapOf<String, String>()
    private val newest = mutableMapOf<String, String>()

    /** The numbers a notification names its people by, when the app that posted it says. */
    private fun numbers(n: Notification): List<String> {
        val x = n.extras
        val uris = mutableListOf<String?>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            @Suppress("DEPRECATION")
            x.getParcelableArrayList<android.app.Person>(Notification.EXTRA_PEOPLE_LIST)?.forEach { uris += it.uri }
            @Suppress("DEPRECATION")
            val last = x.getParcelableArray(Notification.EXTRA_MESSAGES)?.lastOrNull() as? Bundle
            @Suppress("DEPRECATION")
            uris += last?.getParcelable<android.app.Person>("sender_person")?.uri
        }
        return uris.filterNotNull().filter { it.startsWith("tel:") }.map { android.net.Uri.decode(it.removePrefix("tel:")) }
    }

    private fun ours(ctx: Context, n: Notification, title: String, sender: String = "") =
        FamilyPeople.isFamily(ctx, title, sender, runCatching { numbers(n) }.getOrDefault(emptyList()))

    @Synchronized
    fun posted(ctx: Context, sbn: StatusBarNotification) {
        if (!LoudAlert.on(ctx, LoudAlert.FAMILY)) return
        val n = sbn.notification ?: return
        val x = n.extras ?: return
        val key = "seen:${sbn.key}"
        val title = (x.getCharSequence(Notification.EXTRA_TITLE) ?: "").toString()
        if (n.category == Notification.CATEGORY_CALL) {
            // Ringing asks for the whole screen; answered, it no longer does.
            if (n.fullScreenIntent != null && ours(ctx, n, title)) {
                if (calls.add(key)) LoudAlert.ringFor(ctx, key, "📞 $title", CasaText.t("devices.loud_calling"), n.contentIntent, urgent = true)
            } else if (calls.remove(key)) LoudAlert.stop(ctx, key)
            return
        }
        if (sbn.packageName !in WHATSAPP || n.flags and Notification.FLAG_GROUP_SUMMARY != 0 ||
            n.flags and Notification.FLAG_ONGOING_EVENT != 0) return
        val senders = (@Suppress("DEPRECATION") x.getParcelableArray(Notification.EXTRA_MESSAGES))
            .orEmpty().map { (it as? Bundle)?.getCharSequence("sender")?.toString().orEmpty() }
        // The last word is the person's own (no sender, among some that have one): answered.
        if (senders.isNotEmpty() && senders.last().isBlank() && senders.any { it.isNotBlank() }) {
            forget(key)
            LoudAlert.stop(ctx, key)
            return
        }
        if (!ours(ctx, n, title, senders.lastOrNull().orEmpty())) return
        val words = (x.getCharSequence(Notification.EXTRA_TEXT) ?: "").toString()
        val waiting = if (key in rung) rung[key] == words else key in showing
        if (!waiting) rung.remove(key)
        newest[key] = words
        showing[key] = n.contentIntent
        // From the first unanswered message: more of them do not put it off.
        if (!waiting) LoudAlert.ringLater(ctx, key, title, CasaText.t("devices.loud_wrote"))
    }

    private fun forget(key: String) { showing.remove(key); rung.remove(key); newest.remove(key) }

    @Synchronized
    fun removed(ctx: Context, sbn: StatusBarNotification) {
        val key = "seen:${sbn.key}"
        val known = (key in showing) or calls.remove(key)
        forget(key)
        if (known) LoudAlert.stop(ctx, key)
    }

    /** The wait is over. A process restarted meanwhile has forgotten it, and says nothing. */
    @Synchronized
    fun due(ctx: Context, key: String, title: String, text: String) {
        if (key !in showing) return
        rung[key] = newest[key].orEmpty()
        // Said above as if it had rung: a newer one, in the morning, rings.
        if (NightQuiet.now()) return
        LoudAlert.ringFor(ctx, key, "💬 $title", text, showing[key], urgent = false)
    }
}
