package com.chat.app.ntfy

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.RemoteInput
import com.chat.app.MainActivity
import com.chat.app.R
import com.chat.app.ring.NightQuiet
import com.chat.app.ring.SoundLater
import org.json.JSONArray

/**
 * Builds — and rebuilds — an Alfred alert notification, buttons included.
 *
 * This lives outside [NtfyClientService] because [NotifyActionReceiver] has to
 * be able to re-post the *same* notification after a button is pressed: first
 * as "sending", then either gone (the server took it) or back with its buttons
 * and the reason it didn't.
 *
 * Why that matters: dismissing only on a 2xx is the right rule — a button that
 * lies about having been pressed is worse than one that doesn't respond — but
 * "leave the notification exactly as it was" is indistinguishable from "the tap
 * did nothing", which is precisely how a broken button gets reported. A press
 * now always changes something on screen, within milliseconds, whatever the
 * server ends up saying.
 */
object AlertNotification {

    internal const val CHANNEL_MESSAGES = "ntfy_messages"
    private const val KEEP_MS = 4 * 60 * 60_000L

    /**
     * Post (or replace) notification [notifId].
     *
     * [actionsJson] is the ntfy `actions` array, verbatim, carried along so a
     * rebuild can reproduce the buttons without the original message. Passing
     * [statusLine] shows it as the collapsed line and appends it under the body
     * when expanded; [withActions] false drops the buttons for the brief
     * in-flight state, so the same option can't be fired twice. [keep] holds
     * it on screen until a button or a tap answers it; it goes by itself after
     * [KEEP_MS], in case it was answered somewhere else. Not [urgent]: it makes
     * no sound at night ([NightQuiet]), and by day it vibrates first: [unseen] is
     * the second post, with the sound ([SoundLater]).
     */
    fun post(
        context: Context,
        notifId: Int,
        title: String,
        body: String,
        click: String,
        actionsJson: String?,
        statusLine: String? = null,
        withActions: Boolean = true,
        loud: Boolean = false,
        keep: Boolean = false,
        urgent: Boolean = false,
        unseen: Boolean = false,
    ) {
        if (notifId == 0) return
        val tapIntent = PendingIntent.getActivity(
            context, notifId,
            Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                putExtra(MainActivity.EXTRA_DEEP_LINK, true)
                if (click.isNotBlank()) putExtra(MainActivity.EXTRA_OPEN_URL, click)
            },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val quiet = !loud && !urgent && NightQuiet.now()
        if (quiet) NightQuiet.ensureChannel(context)
        // Not for the states after a button: those are being looked at.
        val first = !loud && !urgent && !quiet && !unseen && statusLine == null && SoundLater.applies(context)
        if (first) SoundLater.ensureChannel(context)
        val builder = NotificationCompat.Builder(context,
            if (loud) com.chat.app.ring.LoudAlert.CHANNEL else if (quiet) NightQuiet.CHANNEL
            else if (first) SoundLater.CHANNEL else CHANNEL_MESSAGES)
            .setSmallIcon(R.drawable.ic_stat_ntfy)
            .setContentTitle(title.ifBlank { context.getString(R.string.assistant_name) })
            .setContentText(statusLine ?: body)
            .setAutoCancel(true)
            .setContentIntent(tapIntent)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            // Every state after the first is a replacement of a notification
            // the user is already looking at — buzzing again on each one would
            // punish them for pressing the button.
            .setOnlyAlertOnce(!unseen)
        if (keep) builder.setOngoing(true).setTimeoutAfter(KEEP_MS)
        if (statusLine != null) {
            builder.setStyle(NotificationCompat.BigTextStyle().bigText("$body\n\n$statusLine"))
        }
        if (loud) {
            // Rings until it is opened, answered with a button or swiped away.
            com.chat.app.ring.LoudAlert.ensureChannel(context)
            builder.setDeleteIntent(com.chat.app.ring.LoudAlert.stopIntent(context, "push:$notifId"))
            com.chat.app.ring.LoudAlert.ring(context, "push:$notifId", urgent)
        }
        if (withActions) addActions(context, builder, notifId, title, body, click, actionsJson)
        runCatching { NotificationManagerCompat.from(context).notify(notifId, builder.build()) }
        if (first) SoundLater.schedule(context, notifId, title, body, click, actionsJson, keep)
    }

    /**
     * Action buttons (e.g. a task reminder's "Lista ✓" / "Mas tarde") fire an
     * authenticated call from [NotifyActionReceiver] — no app open needed. Each
     * one also carries the notification it belongs to, so the receiver can put
     * it back the way it found it.
     */
    private fun addActions(
        context: Context,
        builder: NotificationCompat.Builder,
        notifId: Int,
        title: String,
        body: String,
        click: String,
        actionsJson: String?,
    ) {
        if (actionsJson.isNullOrBlank()) return
        val actions = (try {
            JSONArray(actionsJson)
        } catch (e: Exception) { null }) ?: return
        for (i in 0 until actions.length()) {
            val a = actions.optJSONObject(i) ?: continue
            if (!a.optString("action").equals("http", true)) continue
            val isReply = a.optBoolean("reply", false)
            val label = a.optString("label").ifBlank { "OK" }
            val ai = Intent(context, NotifyActionReceiver::class.java).apply {
                putExtra(NotifyActionReceiver.EXTRA_URL, a.optString("url"))
                putExtra(NotifyActionReceiver.EXTRA_METHOD, a.optString("method", "POST"))
                putExtra(NotifyActionReceiver.EXTRA_BODY, a.optString("body"))
                putExtra(NotifyActionReceiver.EXTRA_NOTIF_ID, notifId)
                putExtra(NotifyActionReceiver.EXTRA_CLEAR, a.optBoolean("clear", true))
                putExtra(NotifyActionReceiver.EXTRA_LABEL, label)
                putExtra(NotifyActionReceiver.EXTRA_TITLE, title)
                putExtra(NotifyActionReceiver.EXTRA_TEXT, body)
                putExtra(NotifyActionReceiver.EXTRA_CLICK, click)
                putExtra(NotifyActionReceiver.EXTRA_ACTIONS, actionsJson)
                putExtra(NotifyActionReceiver.EXTRA_CLIENT_ID, a.optString("client_id"))
            }
            // A reply action needs a MUTABLE PendingIntent so the OS can add the typed text.
            val flags = (if (isReply) PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE) or
                PendingIntent.FLAG_UPDATE_CURRENT
            val pi = PendingIntent.getBroadcast(context, notifId + i + 1, ai, flags)
            val ab = NotificationCompat.Action.Builder(0, label, pi)
            if (isReply) {
                ab.addRemoteInput(
                    RemoteInput.Builder(NotifyActionReceiver.KEY_REPLY)
                        .setLabel(a.optString("reply_placeholder").ifBlank { context.getString(R.string.type_here) })
                        .build()
                ).setAllowGeneratedReplies(false)
            }
            builder.addAction(ab.build())
        }
    }
}
