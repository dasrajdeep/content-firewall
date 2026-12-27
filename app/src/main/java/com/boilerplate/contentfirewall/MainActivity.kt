package com.boilerplate.contentfirewall

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.ui.Modifier
import com.boilerplate.contentfirewall.ui.FeedScreen
import com.boilerplate.contentfirewall.ui.theme.ContentFirewallTheme

class MainActivity : ComponentActivity() {
    private val vm: FeedViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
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
}
