package com.boilerplate.contentfirewall

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.browser.customtabs.CustomTabsIntent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.ui.Modifier
import androidx.core.net.toUri
import com.boilerplate.contentfirewall.auth.GoogleAuthManager
import com.boilerplate.contentfirewall.notifications.AlertNotificationHelper
import com.boilerplate.contentfirewall.ui.FeedScreen
import com.boilerplate.contentfirewall.ui.theme.ContentFirewallTheme

class MainActivity : ComponentActivity() {
    private val vm: FeedViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AlertNotificationHelper.ensureChannel(this)
        handleAlertIntent(intent)
        enableEdgeToEdge()
        setContent {
            ContentFirewallTheme {
                Scaffold(modifier = Modifier.fillMaxSize()) { innerPadding ->
                    if (vm.userEmail == null) {
                        com.boilerplate.contentfirewall.ui.SignInScreen(vm, Modifier.padding(innerPadding))
                    } else {
                        FeedScreen(vm, Modifier.padding(innerPadding))
                    }
                }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        vm.attachReAuthHandler {
            GoogleAuthManager.signIn(this@MainActivity, BuildConfig.GOOGLE_WEB_CLIENT_ID)
        }
        vm.onAppStart()
    }

    override fun onStop() {
        vm.detachReAuthHandler()
        super.onStop()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleAlertIntent(intent)
    }

    private fun handleAlertIntent(intent: Intent?) {
        val alertId = intent?.getStringExtra(AlertNotificationHelper.EXTRA_ALERT_ID)
        val alertUrl = intent?.getStringExtra(AlertNotificationHelper.EXTRA_ALERT_URL)
        if (!alertId.isNullOrBlank()) {
            vm.markAlertRead(alertId)
            intent.removeExtra(AlertNotificationHelper.EXTRA_ALERT_ID)
        }
        if (!alertUrl.isNullOrBlank() && (alertUrl.startsWith("http://", true) || alertUrl.startsWith("https://", true))) {
            intent.removeExtra(AlertNotificationHelper.EXTRA_ALERT_URL)
            try {
                CustomTabsIntent.Builder().setShowTitle(true).build().launchUrl(this, alertUrl.toUri())
            } catch (_: Exception) {
                startActivity(Intent(Intent.ACTION_VIEW, alertUrl.toUri()))
            }
        }
    }
}
