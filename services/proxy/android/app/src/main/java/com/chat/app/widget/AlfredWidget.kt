package com.chat.app.widget

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews
import com.chat.app.MainActivity
import com.chat.app.R
import com.chat.app.casa.CasaActivity
import com.chat.app.family.FamilyActivity

/**
 * The home-screen widget: one row of the app's doors -- the assistant, Casa,
 * Familia Chat, the chores and the shopping list. Nothing in it updates; each
 * button is an intent, so it needs no refresh and no background work.
 *
 * Chores and shopping open the assistant's page at `/tasks` and `/grocery`
 * through the same deep link a notification uses (MainActivity's
 * EXTRA_OPEN_URL), so they land behind the app's lock like everything else.
 */
class AlfredWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, manager: AppWidgetManager, ids: IntArray) {
        val views = RemoteViews(ctx.packageName, R.layout.widget_alfred)
        views.setOnClickPendingIntent(R.id.w_alfred, open(ctx, 1, launcher(ctx, MainActivity::class.java)))
        views.setOnClickPendingIntent(R.id.w_casa, open(ctx, 2, launcher(ctx, CasaActivity::class.java)))
        views.setOnClickPendingIntent(R.id.w_family, open(ctx, 3, launcher(ctx, FamilyActivity::class.java)))
        views.setOnClickPendingIntent(R.id.w_tasks, open(ctx, 4, page(ctx, "/tasks")))
        views.setOnClickPendingIntent(R.id.w_grocery, open(ctx, 5, page(ctx, "/grocery")))
        manager.updateAppWidget(ids, views)
    }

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
