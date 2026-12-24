package com.chat.app.widget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.view.View
import android.widget.RemoteViews
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.chat.app.MainActivity
import com.chat.app.R
import com.chat.app.casa.CasaActivity
import com.chat.app.family.FamilyActivity
import com.chat.app.family.FamilyAlert
import com.chat.app.family.FamilyApi
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * The home-screen widget. On top, what is coming for this person, in one list
 * (`/chat/api/upcoming`): their reminders and events, read from their own
 * Alfred; today's chores still to do; the next hours of the phone's own
 * calendars (calendar/CalendarSync); and what the parents announced to the
 * family. + makes a reminder from a sentence, a dictation or a photo
 * (QuickAddActivity) -- or, for a parent, an announcement. A row opens where
 * it lives: Alfred, the chores, the calendar app, or the family group of
 * Familia Chat.
 * Below, one row of the app's doors: the assistant, Casa, Familia Chat, the
 * chores and the shopping list.
 *
 * The list is kept on the phone and redrawn from there, so the widget is never
 * blank for want of a network; it is fetched again when the widget is placed,
 * every half hour while there is a network, when the list is tapped, and after
 * something is added.
 */
class AlfredWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, manager: AppWidgetManager, ids: IntArray) {
        draw(ctx, manager, ids)
        RefreshWorker.schedule(ctx)
        refreshAsync(ctx)
    }

    override fun onReceive(ctx: Context, intent: Intent) {
        super.onReceive(ctx, intent)
        if (intent.action == ACTION_REFRESH) refreshAsync(ctx)
    }

    override fun onDisabled(ctx: Context) {
        WorkManager.getInstance(ctx).cancelUniqueWork(RefreshWorker.NAME)
    }

    private fun refreshAsync(ctx: Context) {
        val pending = goAsync()
        Thread {
            try { refresh(ctx.applicationContext) } finally { pending.finish() }
        }.start()
    }

    /** Fetches the half hour's work: the next reminders, on a network. */
    class RefreshWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
        override fun doWork(): Result {
            refresh(applicationContext)
            return Result.success()
        }

        companion object {
            const val NAME = "alfred-widget-refresh"
            fun schedule(ctx: Context) {
                val request = PeriodicWorkRequestBuilder<RefreshWorker>(30, TimeUnit.MINUTES)
                    .setConstraints(Constraints.Builder()
                        .setRequiredNetworkType(NetworkType.CONNECTED).build())
                    .build()
                WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(
                    NAME, ExistingPeriodicWorkPolicy.KEEP, request)
            }
        }
    }

    companion object {
        const val ACTION_REFRESH = "com.chat.app.widget.REFRESH"
        private const val ROWS = 5
        private const val PREFS = "alfred_widget"

        /** Fetch the list (network: off the main thread) and redraw every widget. */
        fun refresh(ctx: Context) {
            val answer = FamilyApi.get("/chat/api/upcoming?limit=$ROWS")
            // Keep the last list when the house cannot be reached: a widget
            // that empties every time the phone leaves the wifi is noise.
            if (answer != null && answer.optBoolean("ok")) {
                ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                    .putString("items", (answer.optJSONArray("items") ?: JSONArray()).toString())
                    .apply()
            }
            redraw(ctx)
        }

        fun redraw(ctx: Context) {
            val manager = AppWidgetManager.getInstance(ctx)
            val ids = manager.getAppWidgetIds(ComponentName(ctx, AlfredWidget::class.java))
            if (ids.isNotEmpty()) draw(ctx, manager, ids)
        }

        private fun draw(ctx: Context, manager: AppWidgetManager, ids: IntArray) {
            val views = RemoteViews(ctx.packageName, R.layout.widget_alfred)
            views.setOnClickPendingIntent(R.id.w_alfred, open(ctx, 1, launcher(ctx, MainActivity::class.java)))
            views.setOnClickPendingIntent(R.id.w_casa, open(ctx, 2, launcher(ctx, CasaActivity::class.java)))
            views.setOnClickPendingIntent(R.id.w_family, open(ctx, 3, launcher(ctx, FamilyActivity::class.java)))
            views.setOnClickPendingIntent(R.id.w_tasks, open(ctx, 4, page(ctx, "/tasks")))
            views.setOnClickPendingIntent(R.id.w_grocery, open(ctx, 5, page(ctx, "/grocery")))
            views.setOnClickPendingIntent(R.id.w_add, open(ctx, 6,
                Intent(ctx, QuickAddActivity::class.java)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)))
            // Tapping the list asks again: what is on it may have just fired.
            views.setOnClickPendingIntent(R.id.w_upcoming, PendingIntent.getBroadcast(ctx, 7,
                Intent(ctx, AlfredWidget::class.java).setAction(ACTION_REFRESH),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE))

            val now = System.currentTimeMillis()
            // What has passed goes at once, not at the next fetch: a timed
            // item a minute past its time, a family plan an hour past.
            // A calendar event stays while it is on, until it ends.
            val items = cached(ctx).filter {
                val at = it.optLong("at_ms")
                if (it.optString("kind") == "event") return@filter it.optLong("end_ms", at) > now
                at == 0L || at > now - (if (it.optString("kind") == "announce") 3_600_000 else 60_000)
            }.take(ROWS)
            val rows = listOf(
                Triple(R.id.w_item0, R.id.w_item0_when, R.id.w_item0_what),
                Triple(R.id.w_item1, R.id.w_item1_when, R.id.w_item1_what),
                Triple(R.id.w_item2, R.id.w_item2_when, R.id.w_item2_what),
                Triple(R.id.w_item3, R.id.w_item3_when, R.id.w_item3_what),
                Triple(R.id.w_item4, R.id.w_item4_when, R.id.w_item4_what),
            )
            rows.forEachIndexed { i, (row, whenId, whatId) ->
                val item = items.getOrNull(i)
                views.setViewVisibility(row, if (item == null) View.GONE else View.VISIBLE)
                if (item != null) {
                    views.setTextViewText(whenId, label(ctx, item, now))
                    views.setTextViewText(whatId, what(item))
                    views.setOnClickPendingIntent(row, open(ctx, 20 + i, target(ctx, item)))
                }
            }
            views.setViewVisibility(R.id.w_empty, if (items.isEmpty()) View.VISIBLE else View.GONE)
            manager.updateAppWidget(ids, views)
        }

        private fun cached(ctx: Context): List<JSONObject> {
            val raw = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("items", null)
                ?: return emptyList()
            return try {
                val arr = JSONArray(raw)
                (0 until arr.length()).mapNotNull { arr.optJSONObject(it) }
            } catch (e: Exception) {
                emptyList()
            }
        }

        /** The left column: when, or what kind of thing it is when it has no time. */
        private fun label(ctx: Context, item: JSONObject, now: Long): String {
            val at = item.optLong("at_ms")
            val kind = item.optString("kind")
            if (at == 0L) return when {
                kind == "grocery" -> "🛒"
                kind == "announce" -> "📢"
                item.optBoolean("waiting") -> ctx.getString(R.string.unconfirmed)
                item.optBoolean("overdue") -> ctx.getString(R.string.late)
                else -> ctx.getString(R.string.today)
            }
            val allDay = (kind == "announce" || kind == "event") && item.optBoolean("all_day")
            if (kind == "event" && !allDay && at <= now) return ctx.getString(R.string.now)
            val text = if (allDay) dayText(ctx, at, now) else whenText(ctx, at, now)
            return text + if (item.optBoolean("recurring")) " ↻" else ""
        }

        /** The right column: a reminder rings, a family thing says who said it. */
        private fun what(item: JSONObject): String {
            val text = item.optString("text")
            return when (item.optString("kind")) {
                "announce" -> item.optString("by").let { if (it.isBlank()) "📢 $text" else "📢 $it: $text" }
                "reminder" -> "🔔 $text"
                "event" -> "📅 $text"
                else -> text
            }
        }

        /** Where a row opens: the family group, the chores, the phone's calendar
         *  at the event's time, or the chat with Alfred. */
        private fun target(ctx: Context, item: JSONObject): Intent = when (item.optString("kind")) {
            "event" -> Intent(Intent.ACTION_VIEW, android.net.Uri.parse(
                "content://com.android.calendar/time/${item.optLong("at_ms")}"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            "announce" -> Intent(ctx, FamilyActivity::class.java)
                .setAction("com.chat.app.widget.OPEN_FAMILY_GROUP")
                .putExtra(FamilyAlert.EXTRA_THREAD, "g:family")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            "task" -> page(ctx, "/tasks")
            "grocery" -> page(ctx, "/grocery")
            else -> launcher(ctx, MainActivity::class.java)
        }

        /** "hoy", "mañana", "sáb" this week, "14/12" further on. */
        private fun dayText(ctx: Context, ms: Long, now: Long): String {
            val words = Locale.getDefault()
            val days = dayNumber(Calendar.getInstance().apply { timeInMillis = ms }) -
                dayNumber(Calendar.getInstance().apply { timeInMillis = now })
            return when (days) {
                0 -> ctx.getString(R.string.today)
                1 -> ctx.getString(R.string.tomorrow)
                in 2..6 -> SimpleDateFormat("EEE", words).format(Date(ms)).trimEnd('.')
                else -> SimpleDateFormat("d/M", words).format(Date(ms))
            }
        }

        /** "16:00" today, "mañana 9:30", "vie 12/12 16:00" further on. */
        private fun whenText(ctx: Context, ms: Long, now: Long): String {
            val words = Locale.getDefault()
            val at = Calendar.getInstance().apply { timeInMillis = ms }
            val today = Calendar.getInstance().apply { timeInMillis = now }
            val days = dayNumber(at) - dayNumber(today)
            val time = SimpleDateFormat("H:mm", words).format(Date(ms))
            return when (days) {
                0 -> time
                1 -> ctx.getString(R.string.tomorrow) + " $time"
                in 2..6 -> SimpleDateFormat("EEE", words).format(Date(ms)).trimEnd('.') + " $time"
                else -> SimpleDateFormat("d/M", words).format(Date(ms)) + " $time"
            }
        }

        private fun dayNumber(c: Calendar) =
            c.get(Calendar.YEAR) * 400 + c.get(Calendar.DAY_OF_YEAR)

        /** What the launcher icon sends: the screen comes back as it was left, not restarted. */
        private fun launcher(ctx: Context, cls: Class<*>) = Intent(ctx, cls)
            .setAction(Intent.ACTION_MAIN)
            .addCategory(Intent.CATEGORY_LAUNCHER)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED)

        /** A page of the assistant's, the way a notification opens one (AlertNotification). */
        private fun page(ctx: Context, path: String) = Intent(ctx, MainActivity::class.java)
            // A distinct action per page, or Android treats the two intents as one
            // and both buttons open whichever was registered last.
            .setAction("com.chat.app.widget.OPEN$path")
            .putExtra(MainActivity.EXTRA_DEEP_LINK, true)
            .putExtra(MainActivity.EXTRA_OPEN_URL, path)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)

        private fun open(ctx: Context, code: Int, intent: Intent): PendingIntent =
            PendingIntent.getActivity(ctx, code, intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }
}
