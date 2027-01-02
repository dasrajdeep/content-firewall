package com.boilerplate.contentfirewall.ui

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.browser.customtabs.CustomTabsIntent
import androidx.core.net.toUri
import com.boilerplate.contentfirewall.FeedViewModel
import com.boilerplate.contentfirewall.R
import com.boilerplate.contentfirewall.data.AlertItem
import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.CustomFeed
import com.boilerplate.contentfirewall.data.FeedApi
import com.boilerplate.contentfirewall.data.FilterRule
import com.boilerplate.contentfirewall.data.ImageCache
import com.boilerplate.contentfirewall.data.SENTIMENTS
import com.boilerplate.contentfirewall.data.passesFilters
import com.boilerplate.contentfirewall.notifications.AlertNotificationHelper
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.launch

private val Positive = Color(0xFF2E9E5B)
private val Neutral = Color(0xFFD4A017)
private val Negative = Color(0xFFD64545)
private val AlertAccent = Color(0xFFE07A16)

private enum class AppDestination(val label: String, val iconRes: Int) {
    FEED("Feed", R.drawable.ic_feed),
    RULES("Rules", R.drawable.ic_rules),
    ALERTS("Alerts", R.drawable.ic_notifications),
    SETTINGS("Settings", R.drawable.ic_settings),
}

private fun filterActionColor(action: String?) = when (action?.lowercase()) {
    "deny" -> Negative
    "alert" -> AlertAccent
    else -> Positive
}

private fun sentimentColor(s: String?) = when (s) {
    "positive" -> Positive
    "neutral" -> Neutral
    "negative" -> Negative
    else -> Color.Gray
}

private fun isHttp(url: String) = url.startsWith("http://", true) || url.startsWith("https://", true)

private fun fmtMs(ms: Long) = if (ms < 1000) "$ms ms" else "%.1f s".format(ms / 1000.0)

@Composable
fun MainAppScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    var currentTab by rememberSaveable { mutableStateOf(AppDestination.FEED) }

    Scaffold(
        modifier = modifier.fillMaxSize(),
        bottomBar = {
            NavigationBar {
                AppDestination.entries.forEach { destination ->
                    NavigationBarItem(
                        selected = currentTab == destination,
                        onClick = {
                            currentTab = destination
                            if (destination == AppDestination.ALERTS) {
                                vm.refreshAlerts()
                            }
                        },
                        icon = {
                            if (destination == AppDestination.ALERTS && vm.unreadAlertCount > 0) {
                                BadgedBox(
                                    badge = {
                                        Badge {
                                            Text(
                                                if (vm.unreadAlertCount > 99) "99+" else vm.unreadAlertCount.toString(),
                                            )
                                        }
                                    },
                                ) {
                                    Icon(
                                        painter = painterResource(destination.iconRes),
                                        contentDescription = destination.label,
                                    )
                                }
                            } else {
                                Icon(
                                    painter = painterResource(destination.iconRes),
                                    contentDescription = destination.label,
                                )
                            }
                        },
                        label = { Text(destination.label) },
                    )
                }
            }
        },
    ) { innerPadding ->
        Box(modifier = Modifier.fillMaxSize().padding(innerPadding)) {
            when (currentTab) {
                AppDestination.FEED -> FeedScreen(vm)
                AppDestination.RULES -> RulesScreen(vm)
                AppDestination.ALERTS -> AlertsScreen(vm)
                AppDestination.SETTINGS -> SettingsScreen(vm)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun FeedScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    val listState = rememberLazyListState()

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
        // Dedicated top bar with only the search field and refresh button for maximum width.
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
                        if (vm.hasActiveFiltering) {
                            "Search within filtered feed..."
                        } else {
                            "Filter, e.g. mentions a layoff"
                        },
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
                Text("Enter an optional filter, then tap refresh.", color = Color.Gray)
            }
        } else {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(12.dp),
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
}

@Composable
private fun AlertsScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    val context = LocalContext.current

    Column(modifier.fillMaxSize()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text("News Alerts", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                Text(
                    if (vm.unreadAlertCount > 0) "${vm.unreadAlertCount} unread" else "All caught up",
                    style = MaterialTheme.typography.bodySmall,
                    color = Color.Gray,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (vm.alerts.any { !it.read }) {
                    TextButton(onClick = { vm.markAllAlertsRead() }) {
                        Text("Mark all read", fontSize = 12.sp)
                    }
                }
                IconButton(
                    onClick = { vm.refreshAlerts() },
                    enabled = !vm.alertsLoading,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_refresh),
                        contentDescription = "Refresh alerts",
                    )
                }
            }
        }
        HorizontalDivider()

        Box(modifier = Modifier.fillMaxSize()) {
            if (vm.alertsLoading && vm.alerts.isEmpty()) {
                CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
            } else if (vm.alerts.isEmpty()) {
                Text(
                    "No alerts yet. Add a Filtering rule with the ALERT action (or set the Default rule to ALERT) in Rules.",
                    color = Color.Gray,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.align(Alignment.Center).padding(24.dp),
                )
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    items(vm.alerts, key = { it.id }) { item ->
                        AlertCard(
                            item = item,
                            onClick = {
                                vm.markAlertRead(item.id)
                                if (isHttp(item.link)) launchCustomTab(context, item.link)
                            },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun AlertCard(item: AlertItem, onClick: () -> Unit) {
    val linkable = isHttp(item.link)
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
    ) {
        Column(
            modifier = Modifier.padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                val ruleTag = when {
                    item.rulePriority != null && !item.ruleName.isNullOrBlank() ->
                        "#${item.rulePriority} ${item.ruleName}"
                    item.rulePriority != null -> "Rule #${item.rulePriority}"
                    !item.ruleName.isNullOrBlank() -> item.ruleName
                    else -> "ALERT"
                }
                Surface(
                    color = if (item.read) Color.Gray else AlertAccent,
                    shape = RoundedCornerShape(4.dp),
                ) {
                    Text(
                        ruleTag,
                        color = Color.White,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
                if (!item.read) {
                    Text("NEW", fontSize = 10.sp, fontWeight = FontWeight.Bold, color = AlertAccent)
                }
            }
            Text(
                text = item.title.ifBlank { "Untitled alert" },
                fontWeight = if (item.read) FontWeight.Normal else FontWeight.Bold,
                color = if (linkable) MaterialTheme.colorScheme.primary else Color.Unspecified,
                textDecoration = if (linkable) TextDecoration.Underline else null,
                style = MaterialTheme.typography.titleSmall,
            )
            val meta = listOfNotNull(
                item.source.takeIf { it.isNotBlank() },
                item.published.takeIf { it.isNotBlank() },
            ).joinToString(" \u00b7 ")
            if (meta.isNotBlank()) {
                Text(meta, fontSize = 11.sp, color = Color.Gray)
            }
            item.summary?.takeIf { it.isNotBlank() }?.let {
                Text(it, style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

@Composable
private fun RulesScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    var filteringRules by remember(vm.filteringRules) {
        mutableStateOf(vm.filteringRules.sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id }))
    }
    var defaultRuleAction by remember(vm.defaultRuleAction) {
        mutableStateOf(FeedApi.normalizeDefaultAction(vm.defaultRuleAction))
    }
    var newRulePriorityText by remember {
        mutableStateOf((((vm.filteringRules.maxOfOrNull { it.priority } ?: 0) / 10 + 1) * 10).toString())
    }
    var newRuleAction by remember { mutableStateOf("allow") }
    var newRuleName by remember { mutableStateOf("") }
    var newRulePrompt by remember { mutableStateOf("") }
    var ruleError by remember { mutableStateOf<String?>(null) }
    var webhookEnabled by remember(vm.webhookEnabled) { mutableStateOf(vm.webhookEnabled) }
    var webhookUrlText by remember(vm.webhookUrl) { mutableStateOf(vm.webhookUrl) }
    var webhookUrlError by remember { mutableStateOf(false) }
    var statusMessage by remember { mutableStateOf<String?>(null) }

    val notificationPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission(),
    ) { _ ->
        vm.syncFcmToken()
    }

    val ensureNotificationPermission: () -> Unit = {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            !AlertNotificationHelper.canPostNotifications(context)
        ) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    val hasAlertAction = defaultRuleAction == "alert" ||
        filteringRules.any { it.enabled && it.action == "alert" }

    val saveRules: () -> Unit = {
        val trimmedWebhook = webhookUrlText.trim()
        val isWebhookValid = !hasAlertAction || !webhookEnabled ||
            (isHttp(trimmedWebhook) && trimmedWebhook.none(Char::isWhitespace))
        webhookUrlError = !isWebhookValid
        if (isWebhookValid) {
            vm.updateSettings(
                newBatchSize = vm.batchSize,
                newLoadOnStart = vm.loadOnStart,
                newShowDiagnostics = vm.showDiagnostics,
                newDebugMode = vm.debugMode,
                newFeeds = vm.selectedFeeds,
                newCustomFeeds = vm.customFeeds,
                newFilteringRules = filteringRules,
                newDefaultRuleAction = defaultRuleAction,
                newWebhookEnabled = hasAlertAction && webhookEnabled,
                newWebhookUrl = trimmedWebhook,
            )
            statusMessage = "Filtering rules saved"
        }
    }

    Column(modifier.fillMaxSize()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text("Filtering rules", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                Text(
                    "First match wins · ALLOW, DENY, or ALERT",
                    style = MaterialTheme.typography.bodySmall,
                    color = Color.Gray,
                )
            }
            Button(onClick = saveRules) {
                Text("Save")
            }
        }
        statusMessage?.let { msg ->
            Text(
                msg,
                color = Positive,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
            )
        }
        HorizontalDivider()

        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                "Evaluated in ascending priority order. ALLOW shows in feed, DENY hides from feed & alerts, ALERT shows in feed and sends notifications.",
                fontSize = 12.sp,
                color = Color.Gray,
            )

            filteringRules.forEach { rule ->
                val actionColor = filterActionColor(rule.action)
                Card(modifier = Modifier.fillMaxWidth()) {
                    Column(
                        modifier = Modifier.padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.weight(1f),
                            ) {
                                Surface(
                                    color = actionColor,
                                    shape = RoundedCornerShape(4.dp),
                                ) {
                                    Text(
                                        "#${rule.priority} ${rule.action.uppercase()}",
                                        color = Color.White,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.Bold,
                                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                    )
                                }
                                Text(
                                    rule.name,
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 1,
                                )
                            }
                            Checkbox(
                                checked = rule.enabled,
                                onCheckedChange = { checked ->
                                    filteringRules = filteringRules.map {
                                        if (it.id == rule.id) it.copy(enabled = checked) else it
                                    }
                                    statusMessage = null
                                    if (checked && rule.action == "alert") {
                                        ensureNotificationPermission()
                                    }
                                },
                            )
                        }
                        Text(
                            rule.prompt,
                            style = MaterialTheme.typography.bodyMedium,
                            color = if (rule.enabled) Color.Unspecified else Color.Gray,
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.End,
                        ) {
                            TextButton(
                                onClick = {
                                    val updated = (rule.priority - 10).coerceAtLeast(1)
                                    filteringRules = filteringRules
                                        .map { if (it.id == rule.id) it.copy(priority = updated) else it }
                                        .sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
                                    statusMessage = null
                                },
                            ) { Text("-10") }
                            TextButton(
                                onClick = {
                                    val updated = (rule.priority + 10).coerceAtMost(9999)
                                    filteringRules = filteringRules
                                        .map { if (it.id == rule.id) it.copy(priority = updated) else it }
                                        .sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
                                    statusMessage = null
                                },
                            ) { Text("+10") }
                            TextButton(
                                onClick = {
                                    filteringRules = filteringRules.filterNot { it.id == rule.id }
                                    statusMessage = null
                                },
                            ) { Text("Remove", color = Negative) }
                        }
                    }
                }
            }

            // Terminal Default Rule (always evaluated last)
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Surface(
                            color = filterActionColor(defaultRuleAction),
                            shape = RoundedCornerShape(4.dp),
                        ) {
                            Text(
                                "DEFAULT ${defaultRuleAction.uppercase()}",
                                color = Color.White,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                            )
                        }
                        Text(
                            "Default rule",
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                    Text(
                        "Applied when no rule above matches an article.",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color.Gray,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        for (act in listOf("allow", "deny", "alert")) {
                            FilterChip(
                                selected = defaultRuleAction == act,
                                onClick = {
                                    defaultRuleAction = act
                                    statusMessage = null
                                    if (act == "alert") ensureNotificationPermission()
                                },
                                label = { Text(act.uppercase()) },
                            )
                        }
                    }
                }
            }

            HorizontalDivider()

            // Add new Filtering rule form
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Add filtering rule", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = newRulePriorityText,
                        onValueChange = {
                            newRulePriorityText = it.filter(Char::isDigit).take(4)
                            ruleError = null
                        },
                        label = { Text("Priority") },
                        singleLine = true,
                        modifier = Modifier.width(104.dp),
                    )
                    OutlinedTextField(
                        value = newRuleName,
                        onValueChange = { newRuleName = it.take(80) },
                        label = { Text("Rule name") },
                        placeholder = { Text("optional") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    for (act in listOf("allow", "deny", "alert")) {
                        FilterChip(
                            selected = newRuleAction == act,
                            onClick = {
                                newRuleAction = act
                                if (act == "alert") ensureNotificationPermission()
                            },
                            label = { Text(act.uppercase()) },
                        )
                    }
                }
                OutlinedTextField(
                    value = newRulePrompt,
                    onValueChange = {
                        newRulePrompt = it.take(500)
                        ruleError = null
                    },
                    label = { Text("Rule match prompt") },
                    placeholder = { Text("e.g. AI breakthroughs, policy changes, or clickbait") },
                    isError = ruleError != null,
                    modifier = Modifier.fillMaxWidth(),
                    minLines = 2,
                    maxLines = 4,
                )
                ruleError?.let { Text(it, color = Negative, fontSize = 12.sp) }
                OutlinedButton(
                    onClick = {
                        val prio = newRulePriorityText.toIntOrNull()
                        val trimmedPrompt = newRulePrompt.trim()
                        if (prio == null || prio !in 1..9999) {
                            ruleError = "Priority must be between 1 and 9999"
                        } else if (trimmedPrompt.isEmpty()) {
                            ruleError = "Enter a rule prompt"
                        } else if (filteringRules.size >= 20) {
                            ruleError = "Maximum of 20 filtering rules reached"
                        } else {
                            if (newRuleAction == "alert") ensureNotificationPermission()
                            val id = FeedApi.filterRuleIdFor(prio, newRuleAction, trimmedPrompt)
                            val displayName = newRuleName.trim().ifEmpty { "Rule #$prio" }
                            val newRule = FilterRule(
                                id = id,
                                priority = prio,
                                name = displayName,
                                action = newRuleAction,
                                prompt = trimmedPrompt,
                                enabled = true,
                                channels = if (newRuleAction == "alert") listOf("fcm", "webhook") else emptyList(),
                            )
                            val nextRules = (filteringRules.filterNot { it.id == id } + newRule)
                                .sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
                            filteringRules = nextRules
                            newRulePriorityText = (((nextRules.maxOfOrNull { it.priority } ?: 0) / 10 + 1) * 10).toString()
                            newRuleName = ""
                            newRulePrompt = ""
                            ruleError = null
                            statusMessage = null
                        }
                    },
                ) {
                    Text("+ Add filtering rule")
                }
            }

            if (hasAlertAction) {
                HorizontalDivider()
                Text(
                    "Saving immediately evaluates ALERT rules against your selected feeds (plus 30-day archive) and keeps monitoring in the background.",
                    fontSize = 12.sp,
                    color = Color.Gray,
                )
                Row(
                    modifier = Modifier.fillMaxWidth().clickable {
                        webhookEnabled = !webhookEnabled
                        webhookUrlError = false
                        statusMessage = null
                    },
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Webhook channel (optional)", style = MaterialTheme.typography.bodyLarge)
                        Text(
                            "Also POST matched alerts to Slack, Discord, ntfy, or a custom URL",
                            fontSize = 12.sp,
                            color = Color.Gray,
                        )
                    }
                    Switch(
                        checked = webhookEnabled,
                        onCheckedChange = {
                            webhookEnabled = it
                            webhookUrlError = false
                            statusMessage = null
                        },
                    )
                }
                if (webhookEnabled) {
                    OutlinedTextField(
                        value = webhookUrlText,
                        onValueChange = {
                            webhookUrlText = it.take(500)
                            webhookUrlError = false
                            statusMessage = null
                        },
                        label = { Text("Webhook URL") },
                        placeholder = { Text("https://hooks.slack.com/services/...") },
                        isError = webhookUrlError,
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    if (webhookUrlError) {
                        Text(
                            "Enter a valid http:// or https:// webhook URL",
                            color = Negative,
                            fontSize = 12.sp,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SettingsScreen(vm: FeedViewModel, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var batchSizeText by remember(vm.batchSize) { mutableStateOf(vm.batchSize.toString()) }
    var loadOnStart by remember(vm.loadOnStart) { mutableStateOf(vm.loadOnStart) }
    var showDiagnostics by remember(vm.showDiagnostics) { mutableStateOf(vm.showDiagnostics) }
    var debugMode by remember(vm.debugMode) { mutableStateOf(vm.debugMode) }
    var batchError by remember { mutableStateOf(false) }
    var selectedFeeds by remember(vm.selectedFeeds) { mutableStateOf(vm.selectedFeeds) }
    var customFeeds by remember(vm.customFeeds) { mutableStateOf(vm.customFeeds) }
    var newFeedName by remember { mutableStateOf("") }
    var newFeedUrl by remember { mutableStateOf("") }
    var customFeedError by remember { mutableStateOf<String?>(null) }
    var catalog by remember { mutableStateOf<com.boilerplate.contentfirewall.data.FeedCatalog?>(null) }
    var feedsError by remember { mutableStateOf<String?>(null) }
    var statusMessage by remember { mutableStateOf<String?>(null) }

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
            // Handled by ViewModel re-auth
        } catch (_: Exception) {
            feedsError = "Unable to load feeds from server"
        }
    }

    val saveSettings: () -> Unit = {
        val parsedBatch = batchSizeText.toIntOrNull()
        val isBatchValid = parsedBatch != null && parsedBatch in 1..50
        batchError = !isBatchValid
        if (isBatchValid) {
            vm.updateSettings(
                newBatchSize = parsedBatch,
                newLoadOnStart = loadOnStart,
                newShowDiagnostics = showDiagnostics,
                newDebugMode = debugMode,
                newFeeds = selectedFeeds,
                newCustomFeeds = customFeeds,
                newFilteringRules = vm.filteringRules,
                newDefaultRuleAction = vm.defaultRuleAction,
                newWebhookEnabled = vm.webhookEnabled,
                newWebhookUrl = vm.webhookUrl,
            )
            statusMessage = "Settings saved"
        }
    }

    Column(modifier.fillMaxSize()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("Settings", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
            Button(onClick = saveSettings) {
                Text("Save")
            }
        }
        statusMessage?.let { msg ->
            Text(
                msg,
                color = Positive,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
            )
        }
        HorizontalDivider()

        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            // Feed fetch settings
            Column {
                OutlinedTextField(
                    value = batchSizeText,
                    onValueChange = {
                        batchSizeText = it.filter { ch -> ch.isDigit() }.take(2)
                        batchError = false
                        statusMessage = null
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

            // News feeds section
            Text("News feeds", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            val builtInFeeds = catalog?.feeds?.filter { !it.isCustom } ?: listOf(
                com.boilerplate.contentfirewall.data.FeedOption("google", "Google News"),
            )
            builtInFeeds.forEach { feed ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = true, onCheckedChange = null, enabled = false)
                    Column {
                        Text(feed.name, style = MaterialTheme.typography.bodyLarge)
                        Text("Mandatory built-in feed", fontSize = 12.sp, color = Color.Gray)
                    }
                }
            }
            if (customFeeds.isNotEmpty()) {
                Text("Optional custom feeds", style = MaterialTheme.typography.titleSmall)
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
                            statusMessage = null
                        })
                        Column(modifier = Modifier.weight(1f)) {
                            Text(cf.name, style = MaterialTheme.typography.bodyMedium)
                            Text(cf.url, fontSize = 11.sp, color = Color.Gray, maxLines = 1)
                        }
                        TextButton(
                            onClick = {
                                customFeeds = customFeeds.filterNot { it.id == cf.id }
                                selectedFeeds = (selectedFeeds.orEmpty() - cf.id) + (catalog?.defaults ?: setOf("google"))
                                statusMessage = null
                            },
                        ) {
                            Text("Remove", fontSize = 12.sp, color = Negative)
                        }
                    }
                }
            }

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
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
                OutlinedButton(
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
                            statusMessage = null
                        }
                    },
                ) {
                    Text("+ Add feed")
                }
            }
            feedsError?.let { Text(it, color = Negative, fontSize = 12.sp) }

            HorizontalDivider()

            // Display & behavior switches
            Text("Display & behavior", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)

            Row(
                modifier = Modifier.fillMaxWidth().clickable {
                    loadOnStart = !loadOnStart
                    statusMessage = null
                },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Load on start", style = MaterialTheme.typography.bodyLarge)
                    Text("Automatically fetch articles when opened", fontSize = 12.sp, color = Color.Gray)
                }
                Switch(
                    checked = loadOnStart,
                    onCheckedChange = {
                        loadOnStart = it
                        statusMessage = null
                    },
                )
            }

            Row(
                modifier = Modifier.fillMaxWidth().clickable {
                    showDiagnostics = !showDiagnostics
                    statusMessage = null
                },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Show diagnostics", style = MaterialTheme.typography.bodyLarge)
                    Text("Show feed, article, decision, and summary timings", fontSize = 12.sp, color = Color.Gray)
                }
                Switch(
                    checked = showDiagnostics,
                    onCheckedChange = {
                        showDiagnostics = it
                        statusMessage = null
                    },
                )
            }

            Row(
                modifier = Modifier.fillMaxWidth().clickable {
                    debugMode = !debugMode
                    statusMessage = null
                },
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Debug mode", style = MaterialTheme.typography.bodyLarge)
                    Text("Show sentiment filter pills (positive, neutral, negative)", fontSize = 12.sp, color = Color.Gray)
                }
                Switch(
                    checked = debugMode,
                    onCheckedChange = {
                        debugMode = it
                        statusMessage = null
                    },
                )
            }

            HorizontalDivider()

            // Account section
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Account", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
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
                                style = MaterialTheme.typography.bodyLarge,
                            )
                            Text(vm.userEmail ?: "", fontSize = 12.sp, color = Color.Gray)
                        }
                        OutlinedButton(onClick = { vm.onSignedOut(context) }) {
                            Text("Sign out")
                        }
                    }
                } else {
                    val defaultClientId = com.boilerplate.contentfirewall.BuildConfig.GOOGLE_WEB_CLIENT_ID
                    Button(
                        onClick = {
                            scope.launch {
                                val result = com.boilerplate.contentfirewall.auth.GoogleAuthManager.signIn(context, defaultClientId)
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
    }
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
                if (a.filterAction == "alert" || (debugMode && !a.filterAction.isNullOrBlank())) {
                    val ruleTag = when {
                        a.matchedRulePriority != null && !a.matchedRuleName.isNullOrBlank() ->
                            "${a.filterAction!!.uppercase()} \u00b7 #${a.matchedRulePriority} ${a.matchedRuleName}"
                        !a.matchedRuleName.isNullOrBlank() ->
                            "${a.filterAction!!.uppercase()} \u00b7 ${a.matchedRuleName}"
                        else -> a.filterAction!!.uppercase()
                    }
                    Surface(
                        color = filterActionColor(a.filterAction),
                        shape = RoundedCornerShape(4.dp),
                    ) {
                        Text(
                            ruleTag,
                            color = Color.White,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                        )
                    }
                }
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
                    val parts = buildList {
                        a.feedFetchMs?.let { add("feed ${fmtMs(it)}") }
                        add("article ${fmtMs(a.fetchMs)}${if (a.cached) " (cached)" else ""}")
                        if (a.decisionMs != null || a.summaryMs != null) {
                            a.decisionMs?.let { add("decision ${fmtMs(it)}") }
                            a.summaryMs?.let { add("summary ${fmtMs(it)}") }
                        } else {
                            add("LLM ${fmtMs(a.llmMs)}")
                        }
                    }
                    Text(
                        parts.joinToString(" \u00b7 "),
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
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(16f / 9f)
                .clip(RoundedCornerShape(topStart = 12.dp, topEnd = 12.dp)),
        )
    }
}
