package com.boilerplate.contentfirewall.notifications

import android.content.Context
import com.boilerplate.contentfirewall.DEFAULT_BASE_URL
import com.boilerplate.contentfirewall.data.FeedApi
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

class ContentFirewallMessagingService : FirebaseMessagingService() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        val prefs = getSharedPreferences("settings", Context.MODE_PRIVATE)
        prefs.edit().putString("fcmToken", token).apply()

        val idToken = prefs.getString("userIdToken", null)
        if (!idToken.isNullOrBlank()) {
            serviceScope.launch {
                FeedApi.registerFcmToken(DEFAULT_BASE_URL, idToken, token)
            }
        }
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        val data = message.data
        val alertId = data["alertId"] ?: message.messageId ?: System.currentTimeMillis().toString()
        val title = data["title"] ?: message.notification?.title ?: "News Alert"
        val summary = data["summary"] ?: message.notification?.body ?: ""
        val link = data["link"] ?: ""
        val source = data["source"] ?: ""

        AlertNotificationHelper.showAlertNotification(
            context = applicationContext,
            alertId = alertId,
            title = title,
            summary = summary,
            link = link,
            source = source,
        )
    }
}
