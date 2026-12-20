package com.chat.app.calendar

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import com.chat.app.AppLog
import com.chat.app.family.FamilyApi
import com.chat.app.widget.AlfredWidget
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Every calendar on this phone, sent to HomeCore so Alfred can read it.
 *
 * Android keeps all of them in one provider: each Google account, Outlook
 * (when the Outlook app's "Sync calendars" is on), Samsung's own, a work
 * Exchange account. So reading `CalendarContract.Instances` once covers every
 * account, recurring events already expanded into their occurrences.
 *
 * What is sent is a snapshot, from yesterday to five weeks out: HomeCore
 * replaces what it had with it, so a deleted or moved event is right after the
 * next sync with nothing to reconcile. Read-only: nothing here writes to a
 * calendar.
 *
 * Sent when the app comes to the foreground (throttled) and hourly by
 * [CalendarSyncWorker], which survives the app being closed.
 */
object CalendarSync {
    private const val TAG = "AlfredCal"
    private const val BACK_MS = 24L * 3_600_000
    private const val AHEAD_MS = 35L * 24 * 3_600_000
    private const val MAX_EVENTS = 2000
    private const val MIN_GAP_MS = 5L * 60_000          // foreground syncs at most this often
    @Volatile private var lastSent = 0L

    fun allowed(context: Context): Boolean =
        context.checkSelfPermission(Manifest.permission.READ_CALENDAR) == PackageManager.PERMISSION_GRANTED

    /** From the foreground: off the main thread, and not again within minutes. */
    fun syncSoon(context: Context) {
        if (!allowed(context)) return
        val now = System.currentTimeMillis()
        if (now - lastSent < MIN_GAP_MS) return
        lastSent = now
        val app = context.applicationContext
        Thread { send(app) }.start()
    }

    /** Blocking: read and POST. Returns false only when it should be retried. */
    fun send(context: Context): Boolean {
        if (!allowed(context)) return true
        val now = System.currentTimeMillis()
        val from = now - BACK_MS
        val to = now + AHEAD_MS
        val events = JSONArray()
        val calendars = LinkedHashMap<String, JSONObject>()
        try {
            readCalendars(context, calendars)
            readEvents(context, from, to, events, calendars)
        } catch (e: SecurityException) {
            return true                                   // permission withdrawn: nothing to send
        } catch (e: Exception) {
            AppLog.log(context, TAG, "calendar read failed", e)
            return true
        }
        val body = JSONObject()
            .put("from_ms", from).put("to_ms", to)
            .put("events", events)
            .put("calendars", JSONArray(calendars.values))
        val ok = FamilyApi.post("/chat/calendar/sync", body) != null
        if (ok) {
            AppLog.log(context, TAG, "calendar sent: ${events.length()} events from ${calendars.size} calendars")
            AlfredWidget.refresh(context)
        } else {
            AppLog.log(context, TAG, "calendar sync POST failed")
        }
        return ok
    }

    private fun readCalendars(context: Context, out: MutableMap<String, JSONObject>) {
        val cols = arrayOf(
            CalendarContract.Calendars._ID,
            CalendarContract.Calendars.CALENDAR_DISPLAY_NAME,
            CalendarContract.Calendars.ACCOUNT_NAME,
            CalendarContract.Calendars.VISIBLE,
        )
        context.contentResolver.query(CalendarContract.Calendars.CONTENT_URI, cols, null, null, null)?.use { c ->
            while (c.moveToNext()) {
                if (c.getInt(3) == 0) continue            // hidden in the calendar app: hidden here too
                out[c.getLong(0).toString()] = JSONObject()
                    .put("name", c.getString(1).orEmpty())
                    .put("account", c.getString(2).orEmpty())
            }
        }
    }

    private fun readEvents(context: Context, from: Long, to: Long, out: JSONArray,
                           calendars: Map<String, JSONObject>) {
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon().also {
            android.content.ContentUris.appendId(it, from)
            android.content.ContentUris.appendId(it, to)
        }.build()
        val cols = arrayOf(
            CalendarContract.Instances.EVENT_ID,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.EVENT_LOCATION,
            CalendarContract.Instances.CALENDAR_ID,
            CalendarContract.Instances.STATUS,
            CalendarContract.Instances.SELF_ATTENDEE_STATUS,
        )
        context.contentResolver.query(uri, cols, null, null,
            "${CalendarContract.Instances.BEGIN} ASC")?.use { c ->
            while (c.moveToNext() && out.length() < MAX_EVENTS) {
                val cal = calendars[c.getLong(6).toString()] ?: continue   // a hidden calendar
                if (c.getInt(7) == CalendarContract.Instances.STATUS_CANCELED) continue
                if (c.getInt(8) == CalendarContract.Attendees.ATTENDEE_STATUS_DECLINED) continue
                out.put(JSONObject()
                    .put("uid", "${c.getLong(0)}:${c.getLong(1)}")
                    .put("start_ms", c.getLong(1))
                    .put("end_ms", c.getLong(2))
                    .put("title", c.getString(3).orEmpty())
                    .put("all_day", c.getInt(4) == 1)
                    .put("location", c.getString(5).orEmpty())
                    .put("calendar", cal.optString("name"))
                    .put("account", cal.optString("account")))
            }
        }
    }
}

/** The hourly sync, so Alfred's copy is current with the app closed. */
class CalendarSyncWorker(context: Context, params: WorkerParameters) : Worker(context, params) {
    override fun doWork(): Result =
        if (CalendarSync.send(applicationContext)) Result.success() else Result.retry()

    companion object {
        private const val WORK_NAME = "calendar-sync"

        /** Idempotent (KEEP), like the location heartbeat: opening the app does
         *  not push the next run out. A no-op until Calendar is allowed. */
        fun schedule(context: Context) {
            if (!CalendarSync.allowed(context)) return
            val request = PeriodicWorkRequestBuilder<CalendarSyncWorker>(1, TimeUnit.HOURS)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                WORK_NAME, ExistingPeriodicWorkPolicy.KEEP, request)
        }
    }
}
