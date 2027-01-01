package com.boilerplate.contentfirewall.notifications

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.boilerplate.contentfirewall.MainActivity
import com.boilerplate.contentfirewall.R

object AlertNotificationHelper {
    const val CHANNEL_ID = "contentfirewall_alerts"
    const val CHANNEL_NAME = "News Alerts"
    const val GROUP_KEY = "com.boilerplate.contentfirewall.NEWS_ALERTS"
    const val SUMMARY_NOTIFICATION_ID = 1000

    const val EXTRA_ALERT_URL = "extra_alert_url"
    const val EXTRA_ALERT_ID = "extra_alert_id"

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                CHANNEL_NAME,
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                description = "Notifications for news articles matching your alert filter"
            }
            val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            manager?.createNotificationChannel(channel)
        }
    }

    fun canPostNotifications(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return true
        }
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.POST_NOTIFICATIONS,
        ) == PackageManager.PERMISSION_GRANTED
    }

    internal fun notificationIdFor(alertId: String): Int {
        val positive = alertId.hashCode() and 0x7fffffff
        return if (positive == 0 || positive == SUMMARY_NOTIFICATION_ID) {
            SUMMARY_NOTIFICATION_ID + 1
        } else {
            positive
        }
    }

    internal fun formatBody(source: String, summary: String): String {
        val cleanSource = source.trim()
        val cleanSummary = summary.trim()
        return when {
            cleanSource.isNotEmpty() && cleanSummary.isNotEmpty() -> "$cleanSource — $cleanSummary"
            cleanSummary.isNotEmpty() -> cleanSummary
            cleanSource.isNotEmpty() -> cleanSource
            else -> "Tap to read article"
        }
    }

    @SuppressLint("MissingPermission")
    fun showAlertNotification(
        context: Context,
        alertId: String,
        title: String,
        summary: String,
        link: String,
        source: String,
    ) {
        ensureChannel(context)
        if (!canPostNotifications(context)) return

        val notificationId = notificationIdFor(alertId.ifBlank { link.ifBlank { title } })
        val contentTitle = title.trim().ifEmpty { "New News Alert" }
        val body = formatBody(source, summary)

        val tapIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_ALERT_URL, link)
            putExtra(EXTRA_ALERT_ID, alertId)
        }
        val pendingIntent = PendingIntent.getActivity(
            context,
            notificationId,
            tapIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notifications)
            .setContentTitle(contentTitle)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setGroup(GROUP_KEY)
            .setContentIntent(pendingIntent)
            .build()

        val summaryNotification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notifications)
            .setContentTitle(CHANNEL_NAME)
            .setContentText("New matching articles available")
            .setGroup(GROUP_KEY)
            .setGroupSummary(true)
            .setAutoCancel(true)
            .build()

        val manager = NotificationManagerCompat.from(context)
        manager.notify(notificationId, notification)
        manager.notify(SUMMARY_NOTIFICATION_ID, summaryNotification)
    }
}
