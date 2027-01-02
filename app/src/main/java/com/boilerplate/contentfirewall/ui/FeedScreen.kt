package com.boilerplate.contentfirewall.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.browser.customtabs.CustomTabsIntent
import androidx.core.net.toUri
import com.boilerplate.contentfirewall.FeedViewModel
import kotlinx.coroutines.launch
import com.boilerplate.contentfirewall.R
import com.boilerplate.contentfirewall.data.AlertItem
import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.CustomFeed
import com.boilerplate.contentfirewall.data.FeedApi
import com.boilerplate.contentfirewall.data.ImageCache
import com.boilerplate.contentfirewall.data.SENTIMENTS
import com.boilerplate.contentfirewall.data.passesFilters
import com.boilerplate.contentfirewall.notifications.AlertNotificationHelper
import kotlinx.coroutines.flow.filter

private val Positive = Color(0xFF2E9E5B)
private val Neutral = Color(0xFFD4A017)
private val Negative = Color(0xFFD64545)

private fun sentimentColor(s: String?) = when (s) {
    "positive" -> Positive
    "neutral" -> Neutral
    "negative" -> Negative
    else -> Color.Gray
}

private fun isHttp(url: String) = url.startsWith("http://", true) || url.startsWith("https://", true)

private fun fmtMs(ms: Long) = if (ms < 1000) "$ms ms" else "%.1f s".format(ms / 1000.0)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun FeedScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    val listState = rememberLazyListState()
    var showSettingsDialog by remember { mutableStateOf(false) }
    var showAlertsDialog by remember { mutableStateOf(false) }

    val visible by remember {
        derivedStateOf {
            val active = vm.activeFilters.toSet()
            vm.articles.filter { passesFilters(it, vm.filtered, active) }
        }
    }
    val counts by remember {
        derivedStateOf {
            val matchingArticles = vm.articles.filter { it.isMatched(vm.filtered) }
            SENTIMENTS.associateWith { s -> matchingArticles.count { it.sentiment == s } }
        }
    }

    // Load the next page once the end of the list is near; re-evaluated whenever loading finishes.
    LaunchedEffect(listState) {
        snapshotFlow {
            val info = listState.layoutInfo
            val last = info.visibleItemsInfo.lastOrNull()?.index ?: -1
            last >= 0 && last >= info.totalItemsCount - 3 && vm.started && !vm.loading && !vm.done
        }.filter { it }.collect { vm.loadNextPage() }
    }

    Column(modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedTextField(
                value = vm.hintText,
                onValueChange = { vm.hintText = it.take(500) },
                modifier = Modifier.weight(1f),
                singleLine = true,
                placeholder = {
                    Text(
                        if (vm.personalizationEnabled && vm.personalizationPrompt.isNotBlank()) {
                            "Filter personalized feed..."
                        } else {
                            "Filter, e.g. mentions a layoff"
                        }
                    )
                },
            )
            FilledIconButton(
                onClick = { vm.load() },
                enabled = !vm.loading,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_refresh),
                    contentDescription = "Refresh",
                )
            }
            IconButton(
                onClick = {
                    vm.refreshAlerts()
                    showAlertsDialog = true
                },
            ) {
                BadgedBox(
                    badge = {
                        if (vm.unreadAlertCount > 0) {
                            Badge {
                                Text(if (vm.unreadAlertCount > 99) "99+" else vm.unreadAlertCount.toString())
                            }
                        }
                    },
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_notifications),
                        contentDescription = "Alerts",
                    )
                }
            }
            IconButton(
                onClick = { showSettingsDialog = true },
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_settings),
                    contentDescription = "Settings",
                )
            }
        }
        if (vm.debugMode) {
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                for (s in SENTIMENTS) {
                    FilterChip(
                        selected = s in vm.activeFilters,
                        onClick = { vm.toggleFilter(s) },
                        label = { Text("${s.replaceFirstChar { it.uppercase() }}: ${counts[s]}") },
                    )
                }
            }
        }

        if (!vm.started) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("Enter an optional filter, then tap refresh.")
            }
        } else {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                items(visible, key = { it.link }) { ArticleCard(it, vm.filtered, vm.showDiagnostics, vm.debugMode) }
                if (vm.loading) {
                    item(key = "loader") {
                        Box(Modifier.fillMaxWidth().padding(16.dp), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator()
                        }
                    }
                } else if (visible.isEmpty() && vm.done && vm.error == null) {
                    item(key = "empty") {
                        Box(Modifier.fillMaxWidth().padding(32.dp), contentAlignment = Alignment.Center) {
                            Text("No articles matched your criteria.", color = Color.Gray)
                        }
                    }
                }
                vm.error?.let { message ->
                    item(key = "error") {
                        Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                            Text("Failed: $message", color = Negative)
                            TextButton(onClick = { vm.retry() }) { Text("Retry") }
                        }
                    }
                }
            }
        }
    }

    if (showSettingsDialog) {
        SettingsDialog(
            vm = vm,
            currentBatchSize = vm.batchSize,
            currentLoadOnStart = vm.loadOnStart,
            currentShowDiagnostics = vm.showDiagnostics,
            currentDebugMode = vm.debugMode,
            currentFeeds = vm.selectedFeeds,
            currentCustomFeeds = vm.customFeeds,
            currentPersonalizationEnabled = vm.personalizationEnabled,
            currentPersonalizationPrompt = vm.personalizationPrompt,
            currentAlertsEnabled = vm.alertsEnabled,
            currentAlertPrompt = vm.alertPrompt,
            onSave = { batchSize, autoLoad, diagnostics, debugMode, feeds, customFeeds, personalizationEnabled, personalizationPrompt, alertsEnabled, alertPrompt ->
                if (vm.updateSettings(
                        batchSize,
                        autoLoad,
                        diagnostics,
                        debugMode,
                        feeds,
                        personalizationEnabled,
                        personalizationPrompt,
                        alertsEnabled,
                        alertPrompt,
                        customFeeds,
                    )
                ) {
                    showSettingsDialog = false
                }
            },
            onDismiss = { showSettingsDialog = false },
        )
    }

    if (showAlertsDialog) {
        AlertsDialog(
            alerts = vm.alerts,
            loading = vm.alertsLoading,
            onRefresh = { vm.refreshAlerts() },
            onMarkRead = { vm.markAlertRead(it) },
            onMarkAllRead = { vm.markAllAlertsRead() },
            onDismiss = { showAlertsDialog = false },
        )
    }
}

@Composable
private fun AlertsDialog(
    alerts: List<AlertItem>,
    loading: Boolean,
    onRefresh: () -> Unit,
    onMarkRead: (String) -> Unit,
    onMarkAllRead: () -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text("News Alerts")
                if (alerts.any { !it.read }) {
                    TextButton(onClick = onMarkAllRead) {
                        Text("Mark all read", fontSize = 12.sp)
                    }
                }
            }
        },
        text = {
            Box(modifier = Modifier.fillMaxWidth().heightIn(min = 120.dp, max = 420.dp)) {
                if (loading && alerts.isEmpty()) {
                    CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
                } else if (alerts.isEmpty()) {
                    Text(
                        "No alerts yet. Enable News alerts in Settings to receive notifications when articles match your filter.",
                        color = Color.Gray,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.align(Alignment.Center),
                    )
                } else {
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(alerts, key = { it.id }) { item ->
                            val linkable = isHttp(item.link)
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable {
                                        onMarkRead(item.id)
                                        if (linkable) launchCustomTab(context, item.link)
                                    }
                                    .padding(vertical = 4.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                Text(
                                    text = item.title.ifBlank { "Untitled alert" },
                                    fontWeight = if (item.read) FontWeight.Normal else FontWeight.Bold,
                                    color = if (linkable) MaterialTheme.colorScheme.primary else Color.Unspecified,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                                val meta = listOf(item.source, item.published).filter { it.isNotBlank() }.joinToString(" \u00b7 ")
                                if (meta.isNotBlank()) {
                                    Text(meta, fontSize = 11.sp, color = Color.Gray)
                                }
                                item.summary?.takeIf { it.isNotBlank() }?.let {
                                    Text(it, style = MaterialTheme.typography.bodySmall)
                                }
                                HorizontalDivider(modifier = Modifier.padding(top = 4.dp))
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onRefresh, enabled = !loading) {
                Text("Refresh")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("Close")
            }
        },
    )
}

@Composable
private fun SettingsDialog(
    vm: FeedViewModel,
    currentBatchSize: Int,
    currentLoadOnStart: Boolean,
    currentShowDiagnostics: Boolean,
    currentDebugMode: Boolean,
    currentFeeds: Set<String>?,
    currentCustomFeeds: List<CustomFeed>,
    currentPersonalizationEnabled: Boolean,
    currentPersonalizationPrompt: String,
    currentAlertsEnabled: Boolean,
    currentAlertPrompt: String,
    onSave: (Int, Boolean, Boolean, Boolean, Set<String>?, List<CustomFeed>, Boolean, String, Boolean, String) -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var batchSizeText by remember { mutableStateOf(currentBatchSize.toString()) }
    var loadOnStart by remember { mutableStateOf(currentLoadOnStart) }
    var showDiagnostics by remember { mutableStateOf(currentShowDiagnostics) }
    var debugMode by remember { mutableStateOf(currentDebugMode) }
    var personalizationEnabled by remember { mutableStateOf(currentPersonalizationEnabled) }
    var personalizationPromptText by remember { mutableStateOf(currentPersonalizationPrompt) }
    var alertsEnabled by remember { mutableStateOf(currentAlertsEnabled) }
    var alertPromptText by remember { mutableStateOf(currentAlertPrompt) }
    var alertPromptError by remember { mutableStateOf(false) }
    var batchError by remember { mutableStateOf(false) }
    var selectedFeeds by remember { mutableStateOf(currentFeeds) }
    var customFeeds by remember { mutableStateOf(currentCustomFeeds) }
    var newFeedName by remember { mutableStateOf("") }
    var newFeedUrl by remember { mutableStateOf("") }
    var customFeedError by remember { mutableStateOf<String?>(null) }
    var catalog by remember { mutableStateOf<com.boilerplate.contentfirewall.data.FeedCatalog?>(null) }
    var feedsError by remember { mutableStateOf<String?>(null) }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission(),
    ) { _ ->
        vm.syncFcmToken()
    }

    LaunchedEffect(Unit) {
        catalog = null
        try {
            val loaded = vm.fetchFeedsCatalog()
            val serverCustom = loaded.feeds.filter { it.isCustom && !it.url.isNullOrBlank() }
                .map { CustomFeed(id = it.id, name = it.name, url = it.url!!) }
            if (serverCustom.isNotEmpty() && customFeeds.isEmpty()) {
                customFeeds = serverCustom
            }
            val available = loaded.feeds.map { it.id }.toSet() + customFeeds.map { it.id }.toSet()
            val mandatory = loaded.defaults
            selectedFeeds = (selectedFeeds?.intersect(available).orEmpty() + mandatory)
            catalog = loaded
            feedsError = null
        } catch (error: kotlinx.coroutines.CancellationException) {
            throw error
        } catch (_: com.boilerplate.contentfirewall.data.UnauthorizedException) {
            onDismiss()
        } catch (error: Exception) {
            feedsError = "Unable to load feeds from server"
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Settings") },
        text = {
            Column(modifier = Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Column {
                    OutlinedTextField(
                        value = batchSizeText,
                        onValueChange = {
                            batchSizeText = it.filter { ch -> ch.isDigit() }.take(2)
                            batchError = false
                        },
                        label = { Text("Batch size (1-50)") },
                        isError = batchError,
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    if (batchError) {
                        Text(
                            "Batch size must be between 1 and 50",
                            color = Negative,
                            fontSize = 12.sp,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                }

                Text("News feeds", style = MaterialTheme.typography.titleSmall)
                val builtInFeeds = catalog?.feeds?.filter { !it.isCustom } ?: listOf(
                    com.boilerplate.contentfirewall.data.FeedOption("google", "Google News"),
                )
                builtInFeeds.forEach { feed ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = true, onCheckedChange = null, enabled = false)
                        Column {
                            Text(feed.name, style = MaterialTheme.typography.bodyMedium)
                            Text("Mandatory built-in feed", fontSize = 11.sp, color = Color.Gray)
                        }
                    }
                }
                if (customFeeds.isNotEmpty()) {
                    Text("Optional custom feeds", style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(top = 4.dp))
                    customFeeds.forEach { cf ->
                        val checked = selectedFeeds?.contains(cf.id) == true
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(checked = checked, onCheckedChange = { enabled ->
                                val base = selectedFeeds.orEmpty() + (catalog?.defaults ?: setOf("google"))
                                selectedFeeds = if (enabled) base + cf.id else base - cf.id
                                feedsError = null
                            })
                            Column(modifier = Modifier.weight(1f)) {
                                Text(cf.name, style = MaterialTheme.typography.bodyMedium)
                                Text(cf.url, fontSize = 11.sp, color = Color.Gray, maxLines = 1)
                            }
                            TextButton(
                                onClick = {
                                    customFeeds = customFeeds.filterNot { it.id == cf.id }
                                    selectedFeeds = (selectedFeeds.orEmpty() - cf.id) + (catalog?.defaults ?: setOf("google"))
                                },
                            ) {
                                Text("Remove", fontSize = 12.sp, color = Negative)
                            }
                        }
                    }
                }
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Add custom RSS feed", style = MaterialTheme.typography.labelLarge)
                    OutlinedTextField(
                        value = newFeedName,
                        onValueChange = { newFeedName = it.take(80) },
                        label = { Text("Name (optional)") },
                        placeholder = { Text("e.g. Tech News") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = newFeedUrl,
                        onValueChange = {
                            newFeedUrl = it.take(500)
                            customFeedError = null
                        },
                        label = { Text("RSS feed URL") },
                        placeholder = { Text("https://example.com/feed/") },
                        isError = customFeedError != null,
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    customFeedError?.let { Text(it, color = Negative, fontSize = 12.sp) }
                    TextButton(
                        onClick = {
                            val trimmedUrl = newFeedUrl.trim()
                            if (!isHttp(trimmedUrl) || trimmedUrl.any(Char::isWhitespace)) {
                                customFeedError = "Enter a valid http:// or https:// RSS URL"
                            } else if (customFeeds.any { it.url.equals(trimmedUrl, ignoreCase = true) }) {
                                customFeedError = "This feed URL is already added"
                            } else if (customFeeds.size >= 25) {
                                customFeedError = "Maximum of 25 custom feeds reached"
                            } else {
                                val id = FeedApi.customFeedIdFor(trimmedUrl)
                                val displayName = newFeedName.trim().ifEmpty {
                                    trimmedUrl.toUri().host ?: "Custom Feed"
                                }
                                customFeeds = customFeeds + CustomFeed(id = id, name = displayName, url = trimmedUrl)
                                selectedFeeds = selectedFeeds.orEmpty() + id
                                newFeedName = ""
                                newFeedUrl = ""
                                customFeedError = null
                                feedsError = null
                            }
                        },
                    ) {
                        Text("+ Add feed")
                    }
                }
                feedsError?.let { Text(it, color = Negative, fontSize = 12.sp) }

                Row(
                    modifier = Modifier.fillMaxWidth().clickable { loadOnStart = !loadOnStart },
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Load on start", style = MaterialTheme.typography.bodyMedium)
                        Text("Automatically fetch articles when opened", fontSize = 12.sp, color = Color.Gray)
                    }
                    Switch(
                        checked = loadOnStart,
                        onCheckedChange = { loadOnStart = it },
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth().clickable { showDiagnostics = !showDiagnostics },
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Show diagnostics", style = MaterialTheme.typography.bodyMedium)
                        Text("Show fetch and LLM timing information", fontSize = 12.sp, color = Color.Gray)
                    }
                    Switch(
                        checked = showDiagnostics,
                        onCheckedChange = { showDiagnostics = it },
                    )
                }

                Row(
                    modifier = Modifier.fillMaxWidth().clickable { debugMode = !debugMode },
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Debug mode", style = MaterialTheme.typography.bodyMedium)
                        Text("Show sentiment filter pills (positive, neutral, negative)", fontSize = 12.sp, color = Color.Gray)
                    }
                    Switch(
                        checked = debugMode,
                        onCheckedChange = { debugMode = it },
                    )
                }

                // Personalization Section
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 4.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth().clickable { personalizationEnabled = !personalizationEnabled },
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Personalization", style = MaterialTheme.typography.titleSmall)
                            Text(
                                "Automatically filter feed with your personal interests",
                                fontSize = 12.sp,
                                color = Color.Gray,
                            )
                        }
                        Switch(
                            checked = personalizationEnabled,
                            onCheckedChange = { personalizationEnabled = it },
                        )
                    }
                    if (personalizationEnabled) {
                        OutlinedTextField(
                            value = personalizationPromptText,
                            onValueChange = { personalizationPromptText = it.take(500) },
                            label = { Text("Personal interests / filter") },
                            placeholder = { Text("e.g. technology, AI breakthroughs, science") },
                            modifier = Modifier.fillMaxWidth(),
                            minLines = 2,
                            maxLines = 4,
                        )
                        Text(
                            "Applied automatically to every fetch. The top search bar can filter on top of this.",
                            fontSize = 11.sp,
                            color = Color.Gray,
                        )
                    }
                }

                // News Alerts Section
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 4.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    val toggleAlerts: (Boolean) -> Unit = { enabled ->
                        alertsEnabled = enabled
                        alertPromptError = false
                        if (enabled && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                            !AlertNotificationHelper.canPostNotifications(context)
                        ) {
                            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth().clickable { toggleAlerts(!alertsEnabled) },
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("News alerts", style = MaterialTheme.typography.titleSmall)
                            Text(
                                "Notify me when RSS articles match an alert filter",
                                fontSize = 12.sp,
                                color = Color.Gray,
                            )
                        }
                        Switch(
                            checked = alertsEnabled,
                            onCheckedChange = toggleAlerts,
                        )
                    }
                    if (alertsEnabled) {
                        OutlinedTextField(
                            value = alertPromptText,
                            onValueChange = {
                                alertPromptText = it.take(500)
                                alertPromptError = false
                            },
                            label = { Text("Alert filter prompt") },
                            placeholder = { Text("e.g. breaking AI regulation, major outages, or layoffs") },
                            isError = alertPromptError,
                            modifier = Modifier.fillMaxWidth(),
                            minLines = 2,
                            maxLines = 4,
                        )
                        if (alertPromptError) {
                            Text(
                                "Enter an alert filter prompt or turn off News alerts",
                                color = Negative,
                                fontSize = 12.sp,
                            )
                        } else {
                            Text(
                                "Saving immediately checks your selected feeds and keeps monitoring in the background.",
                                fontSize = 11.sp,
                                color = Color.Gray,
                            )
                        }
                    }
                }

                // Account / Google Sign In Section
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 4.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text("Account", style = MaterialTheme.typography.titleSmall)
                    if (vm.userEmail != null) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    vm.userDisplayName ?: "Signed in with Google",
                                    fontWeight = FontWeight.SemiBold,
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                                Text(vm.userEmail ?: "", fontSize = 12.sp, color = Color.Gray)
                            }
                            TextButton(onClick = { vm.onSignedOut(context) }) {
                                Text("Sign out")
                            }
                        }
                    } else {
                        val defaultClientId = com.boilerplate.contentfirewall.BuildConfig.GOOGLE_WEB_CLIENT_ID
                        Button(
                            onClick = {
                                val clientId = defaultClientId
                                scope.launch {
                                    val result = com.boilerplate.contentfirewall.auth.GoogleAuthManager.signIn(context, clientId)
                                    result.onSuccess { user ->
                                        vm.onSignedIn(user.email, user.displayName, user.idToken)
                                    }.onFailure { err ->
                                        if (err !is androidx.credentials.exceptions.GetCredentialCancellationException) {
                                            vm.setAuthFailure(err.message ?: "Google sign-in failed")
                                        }
                                    }
                                }
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_google),
                                contentDescription = null,
                                tint = Color.Unspecified,
                                modifier = Modifier.size(18.dp),
                            )
                            Spacer(Modifier.width(8.dp))
                            Text("Sign in with Google")
                        }
                        vm.authError?.let { msg ->
                            Text(msg, color = Negative, fontSize = 12.sp)
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    val parsedBatch = batchSizeText.toIntOrNull()
                    val isBatchValid = parsedBatch != null && parsedBatch in 1..50
                    val isAlertValid = !alertsEnabled || alertPromptText.trim().isNotEmpty()
                    batchError = !isBatchValid
                    alertPromptError = !isAlertValid

                    if (isBatchValid && isAlertValid) {
                        onSave(
                            parsedBatch,
                            loadOnStart,
                            showDiagnostics,
                            debugMode,
                            selectedFeeds,
                            customFeeds,
                            personalizationEnabled,
                            personalizationPromptText,
                            alertsEnabled,
                            alertPromptText,
                        )
                    }
                },
            ) {
                Text("Save")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

private fun launchCustomTab(context: android.content.Context, url: String) {
    try {
        val uri = url.toUri()
        val customTabsIntent = CustomTabsIntent.Builder()
            .setShowTitle(true)
            .build()
        customTabsIntent.launchUrl(context, uri)
    } catch (_: Exception) {
        val fallbackIntent = android.content.Intent(android.content.Intent.ACTION_VIEW, url.toUri())
        context.startActivity(fallbackIntent)
    }
}

@Composable
private fun ArticleCard(a: Article, filtered: Boolean, showDiagnostics: Boolean, debugMode: Boolean) {
    val context = LocalContext.current
    var expanded by rememberSaveable(a.link) { mutableStateOf(false) }
    val linkable = isHttp(a.link)

    Card(
        modifier = Modifier
            .fillMaxWidth()
            .then(if (linkable) Modifier.clickable { launchCustomTab(context, a.link) } else Modifier),
    ) {
        Column {
            a.image?.takeIf { isHttp(it) }?.let { RemoteImage(it) }
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(verticalAlignment = Alignment.Top) {
                    if (debugMode) {
                        a.matches?.let { m ->
                            Text(
                                if (m) "\u2713 " else "\u2717 ",
                                color = if (m) Positive else Negative,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                    Text(
                        a.title,
                        style = MaterialTheme.typography.titleMedium,
                        color = if (linkable) MaterialTheme.colorScheme.primary else Color.Unspecified,
                        textDecoration = if (linkable) TextDecoration.Underline else null,
                    )
                }
                Text(
                    listOf(a.source, a.published).filter { it.isNotBlank() }.joinToString(" \u00b7 "),
                    style = MaterialTheme.typography.bodySmall,
                    color = Color.Gray,
                )
                if (a.error != null) {
                    Text(a.error, color = Negative)
                } else {
                    a.summary?.let { Text(it) }
                    if (debugMode) {
                        Surface(
                            onClick = { expanded = !expanded },
                            color = sentimentColor(a.sentiment),
                            shape = RoundedCornerShape(50),
                        ) {
                            Text(
                                "${a.sentiment} (${"%.2f".format(a.score ?: 0.0)})",
                                color = Color.White,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.SemiBold,
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp),
                            )
                        }
                        if (expanded) {
                            val note = if (a.textSource == "snippet") " [based on headline only]" else ""
                            Text(
                                (a.rationale ?: "") + note,
                                style = MaterialTheme.typography.bodySmall,
                                color = Color.DarkGray,
                            )
                        }
                    }
                }
                if (showDiagnostics) {
                    Text(
                        "fetch ${fmtMs(a.fetchMs)}${if (a.cached) " (cached)" else ""} \u00b7 LLM ${fmtMs(a.llmMs)}",
                        fontSize = 11.sp,
                        color = Color.Gray,
                    )
                }
            }
        }
    }
}

@Composable
private fun RemoteImage(url: String) {
    // Nothing is drawn until the image loads, and nothing if it fails.
    val bitmap by produceState<androidx.compose.ui.graphics.ImageBitmap?>(null, url) {
        value = ImageCache.load(url)?.asImageBitmap()
    }
    bitmap?.let {
        Image(
            bitmap = it,
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(topStart = 12.dp, topEnd = 12.dp)),
        )
    }
}
