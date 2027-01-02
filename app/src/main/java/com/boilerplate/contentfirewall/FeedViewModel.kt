package com.boilerplate.contentfirewall

import android.app.Application
import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.boilerplate.contentfirewall.auth.GoogleAuthManager
import com.boilerplate.contentfirewall.auth.GoogleUser
import com.boilerplate.contentfirewall.data.AlertItem
import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.CustomFeed
import com.boilerplate.contentfirewall.data.FeedApi
import com.boilerplate.contentfirewall.data.FeedCatalog
import com.boilerplate.contentfirewall.data.FilterRule
import com.boilerplate.contentfirewall.data.UnauthorizedException
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlin.coroutines.resume

private const val DEFAULT_BATCH_SIZE = 5
const val DEFAULT_BASE_URL = BuildConfig.DEFAULT_BASE_URL

class FeedViewModel(app: Application) : AndroidViewModel(app) {
    private val prefs = app.getSharedPreferences("settings", Context.MODE_PRIVATE)

    val baseUrl: String = DEFAULT_BASE_URL
    var batchSize by mutableIntStateOf(prefs.getInt("batchSize", DEFAULT_BATCH_SIZE).coerceIn(1, 50))
        private set
    var hintText by mutableStateOf("")
    var loadOnStart by mutableStateOf(prefs.getBoolean("loadOnStart", false))
        private set
    var showDiagnostics by mutableStateOf(prefs.getBoolean("showDiagnostics", true))
        private set
    var debugMode by mutableStateOf(prefs.getBoolean("debugMode", false))
        private set
    var selectedFeeds by mutableStateOf(prefs.getStringSet("selectedFeeds", null)?.toSet())
        private set
    var customFeeds by mutableStateOf(FeedApi.decodeCustomFeeds(prefs.getString("customFeedsJson", null)))
        private set
    var filteringRules by mutableStateOf(loadInitialFilteringRules())
        private set
    var defaultRuleAction by mutableStateOf(loadInitialDefaultRuleAction())
        private set
    var webhookEnabled by mutableStateOf(prefs.getBoolean("webhookEnabled", false))
        private set
    var webhookUrl by mutableStateOf(prefs.getString("webhookUrl", "") ?: "")
        private set
    var userEmail by mutableStateOf(prefs.getString("userEmail", null))
        private set
    var userDisplayName by mutableStateOf(prefs.getString("userDisplayName", null))
        private set
    var userIdToken by mutableStateOf(prefs.getString("userIdToken", null))
        private set
    var authError by mutableStateOf<String?>(null)
        private set

    val hasAlertRules: Boolean
        get() = defaultRuleAction == "alert" || filteringRules.any { it.enabled && it.action == "alert" }

    val hasActiveFiltering: Boolean
        get() = filteringRules.any { it.enabled } || defaultRuleAction != "allow"

    val articles = mutableStateListOf<Article>()
    val activeFilters = mutableStateListOf<String>()
    val alerts = mutableStateListOf<AlertItem>()
    var unreadAlertCount by mutableIntStateOf(0)
        private set
    var alertsLoading by mutableStateOf(false)
        private set

    var started by mutableStateOf(false)
        private set
    var loading by mutableStateOf(false)
        private set
    var done by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    // The hint is fixed per load so editing the text box mid-scroll doesn't mix results.
    var filtered by mutableStateOf(false)
        private set

    private var sessionId = 0
    private var sessionHint = ""
    private var sessionBatchSize = DEFAULT_BATCH_SIZE
    private var sessionFeeds: Set<String>? = null
    private var offset = 0
    private var job: Job? = null
    private val seen = HashSet<String>()

    private val reAuthMutex = Mutex()
    private var reAuthHandler: (suspend () -> Result<GoogleUser>)? = null
    private var pendingReAuth = false
    private var pendingLoadOnAuth = false

    init {
        if (userEmail != null && loadOnStart) {
            if (!GoogleAuthManager.isTokenExpired(userIdToken)) {
                load()
            } else {
                pendingLoadOnAuth = true
            }
        }
    }

    private fun loadInitialFilteringRules(): List<FilterRule> {
        val unified = prefs.getString("filteringRulesJson", null)
        if (unified != null) {
            return FeedApi.decodeFilterRules(unified)
        }
        val migrated = mutableListOf<FilterRule>()
        if (prefs.getBoolean("alertsEnabled", false)) {
            val legacyAlerts = FeedApi.decodeFilterRules(prefs.getString("alertRulesJson", null), legacyAlertMode = true)
            if (legacyAlerts.isNotEmpty()) {
                migrated.addAll(legacyAlerts)
            } else {
                val legacyPrompt = (prefs.getString("alertPrompt", "") ?: "").trim()
                if (legacyPrompt.isNotEmpty()) {
                    migrated.add(
                        FilterRule(
                            id = FeedApi.filterRuleIdFor(100, "alert", legacyPrompt),
                            priority = 100,
                            name = "Alert rule",
                            action = "alert",
                            prompt = legacyPrompt,
                            channels = listOf("fcm", "webhook"),
                        ),
                    )
                }
            }
        }
        if (prefs.getBoolean("personalizationEnabled", false)) {
            val pPrompt = (prefs.getString("personalizationPrompt", "") ?: "").trim()
            if (pPrompt.isNotEmpty()) {
                val prio = ((migrated.maxOfOrNull { it.priority } ?: 100) + 100).coerceAtMost(9999)
                migrated.add(
                    FilterRule(
                        id = FeedApi.filterRuleIdFor(prio, "allow", pPrompt),
                        priority = prio,
                        name = "Personalization",
                        action = "allow",
                        prompt = pPrompt,
                    ),
                )
            }
        }
        return migrated.sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
    }

    private fun loadInitialDefaultRuleAction(): String {
        val saved = prefs.getString("defaultRuleAction", null)
        if (saved != null) return FeedApi.normalizeDefaultAction(saved)
        if (prefs.getBoolean("personalizationEnabled", false) &&
            !(prefs.getString("personalizationPrompt", "") ?: "").isBlank()
        ) {
            return "deny"
        }
        return "allow"
    }

    fun attachReAuthHandler(handler: suspend () -> Result<GoogleUser>) {
        reAuthHandler = handler
    }

    fun detachReAuthHandler() {
        reAuthHandler = null
    }

    private fun persistCredentials(email: String, displayName: String?, idToken: String) {
        userEmail = email
        userDisplayName = displayName
        userIdToken = idToken
        authError = null
        prefs.edit()
            .putString("userEmail", email)
            .putString("userDisplayName", displayName)
            .putString("userIdToken", idToken)
            .apply()
    }

    private suspend fun handleExpiredSession(message: String) {
        withContext(Dispatchers.Main) {
            userEmail = null
            userDisplayName = null
            userIdToken = null
            authError = message
            pendingReAuth = false
            pendingLoadOnAuth = false
            job?.cancel()
            loading = false
            done = false
            error = null
            prefs.edit()
                .remove("userEmail")
                .remove("userDisplayName")
                .remove("userIdToken")
                .apply()
        }
    }

    /**
     * Re-triggers Google Sign-In via the attached Activity when the ID token is expired or rejected (401).
     * Concurrent callers share a single sign-in prompt via [reAuthMutex].
     */
    suspend fun refreshAuthToken(failedToken: String?): String? = reAuthMutex.withLock {
        val current = userIdToken
        if (!current.isNullOrBlank() && current != failedToken && !GoogleAuthManager.isTokenExpired(current)) {
            return@withLock current
        }

        val handler = reAuthHandler
        if (handler == null) {
            pendingReAuth = true
            return@withLock null
        }

        val result = withContext(Dispatchers.Main) { handler() }
        result.fold(
            onSuccess = { user ->
                withContext(Dispatchers.Main) {
                    persistCredentials(user.email, user.displayName, user.idToken)
                }
                pendingReAuth = false
                user.idToken
            },
            onFailure = { err ->
                val message = if (err is androidx.credentials.exceptions.GetCredentialCancellationException) {
                    "Session expired. Please sign in again."
                } else {
                    err.message ?: "Session expired. Please sign in again."
                }
                handleExpiredSession(message)
                null
            },
        )
    }

    private suspend fun <T> withAuthRetry(block: suspend (String) -> T): T {
        var token = userIdToken
        if (token.isNullOrBlank() || GoogleAuthManager.isTokenExpired(token)) {
            token = refreshAuthToken(token) ?: throw UnauthorizedException()
        }
        return try {
            block(token)
        } catch (e: UnauthorizedException) {
            val freshToken = refreshAuthToken(token) ?: throw e
            block(freshToken)
        }
    }

    fun onAppStart() {
        if (userEmail == null) return
        viewModelScope.launch {
            if (pendingReAuth || pendingLoadOnAuth || GoogleAuthManager.isTokenExpired(userIdToken)) {
                val fresh = refreshAuthToken(userIdToken) ?: return@launch
                if (pendingLoadOnAuth && !started) {
                    pendingLoadOnAuth = false
                    load()
                }
                try {
                    registerCurrentFcmToken(fresh)
                } catch (_: UnauthorizedException) {
                }
                refreshAlerts()
            } else {
                syncFcmToken()
                refreshAlerts()
            }
        }
    }

    suspend fun fetchFeedsCatalog(): FeedCatalog = withAuthRetry { token ->
        FeedApi.fetchFeeds(baseUrl, token)
    }

    fun updateSettings(
        newBatchSize: Int,
        newLoadOnStart: Boolean,
        newShowDiagnostics: Boolean,
        newDebugMode: Boolean,
        newFeeds: Set<String>?,
        newCustomFeeds: List<CustomFeed> = customFeeds,
        newFilteringRules: List<FilterRule> = filteringRules,
        newDefaultRuleAction: String = defaultRuleAction,
        newWebhookEnabled: Boolean = webhookEnabled,
        newWebhookUrl: String = webhookUrl,
    ): Boolean {
        val clampedBatchSize = newBatchSize.coerceIn(1, 50)
        val normalizedRules = newFilteringRules
            .sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
            .take(20)
        val normalizedDefault = FeedApi.normalizeDefaultAction(newDefaultRuleAction)
        val alertsActive = normalizedDefault == "alert" || normalizedRules.any { it.enabled && it.action == "alert" }
        val trimmedWebhookUrl = newWebhookUrl.trim()
        val effectiveWebhookEnabled = alertsActive && newWebhookEnabled && trimmedWebhookUrl.isNotEmpty()
        val normalizedCustomFeeds = newCustomFeeds.distinctBy { it.url.trim() }.take(25)
        val normalizedFeeds = (newFeeds.orEmpty() + "google").toSet()

        batchSize = clampedBatchSize
        loadOnStart = newLoadOnStart
        showDiagnostics = newShowDiagnostics
        debugMode = newDebugMode
        selectedFeeds = normalizedFeeds
        customFeeds = normalizedCustomFeeds
        filteringRules = normalizedRules
        defaultRuleAction = normalizedDefault
        webhookEnabled = effectiveWebhookEnabled
        webhookUrl = trimmedWebhookUrl

        prefs.edit()
            .remove("baseUrl")
            .putInt("batchSize", clampedBatchSize)
            .remove("useCache")
            .putBoolean("loadOnStart", newLoadOnStart)
            .putBoolean("showDiagnostics", newShowDiagnostics)
            .putBoolean("debugMode", newDebugMode)
            .putStringSet("selectedFeeds", normalizedFeeds)
            .putString("customFeedsJson", FeedApi.encodeCustomFeeds(normalizedCustomFeeds))
            .putString("filteringRulesJson", FeedApi.encodeFilterRules(normalizedRules))
            .putString("defaultRuleAction", normalizedDefault)
            .putBoolean("webhookEnabled", effectiveWebhookEnabled)
            .putString("webhookUrl", trimmedWebhookUrl)
            .remove("personalizationEnabled")
            .remove("personalizationPrompt")
            .remove("alertsEnabled")
            .remove("alertPrompt")
            .remove("alertRulesJson")
            .apply()

        // Sync with Firestore in background if logged in
        if (userEmail != null) {
            val region = clientRegion()
            val prefsPayload = com.boilerplate.contentfirewall.data.UserPreferences(
                selectedFeeds = normalizedFeeds,
                batchSize = clampedBatchSize,
                loadOnStart = newLoadOnStart,
                showDiagnostics = newShowDiagnostics,
                debugMode = newDebugMode,
                filteringRules = normalizedRules,
                defaultRuleAction = normalizedDefault,
                webhookEnabled = effectiveWebhookEnabled,
                webhookUrl = trimmedWebhookUrl,
                region = region,
                customFeeds = normalizedCustomFeeds,
            )
            viewModelScope.launch {
                try {
                    withAuthRetry { token ->
                        // Ensure FCM device token is registered before PUT /api/preferences triggers alert evaluation
                        if (alertsActive) {
                            registerCurrentFcmToken(token)
                        }
                        FeedApi.savePreferences(
                            baseUrl = baseUrl,
                            idToken = token,
                            prefs = prefsPayload,
                        )
                    }
                } catch (_: UnauthorizedException) {
                    // Handled by withAuthRetry -> handleExpiredSession
                }
            }
        }
        return true
    }

    private suspend fun fetchFirebaseMessagingToken(): String? = suspendCancellableCoroutine { cont ->
        try {
            FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
                if (!cont.isActive) return@addOnCompleteListener
                if (task.isSuccessful) {
                    cont.resume(task.result)
                } else {
                    cont.resume(prefs.getString("fcmToken", null))
                }
            }
        } catch (_: Exception) {
            if (cont.isActive) cont.resume(prefs.getString("fcmToken", null))
        }
    }

    private suspend fun registerCurrentFcmToken(idToken: String?) {
        if (idToken.isNullOrBlank()) return
        val fcmToken = fetchFirebaseMessagingToken()?.takeIf { it.isNotBlank() } ?: return
        prefs.edit().putString("fcmToken", fcmToken).apply()
        FeedApi.registerFcmToken(baseUrl, idToken, fcmToken)
    }

    fun syncFcmToken() {
        if (userEmail == null) return
        viewModelScope.launch {
            try {
                withAuthRetry { token ->
                    registerCurrentFcmToken(token)
                }
            } catch (_: UnauthorizedException) {
            }
        }
    }

    fun refreshAlerts() {
        if (userEmail == null || alertsLoading) return
        alertsLoading = true
        viewModelScope.launch {
            try {
                val res = withAuthRetry { token ->
                    FeedApi.fetchAlerts(baseUrl, token)
                }
                if (res != null) {
                    alerts.clear()
                    alerts.addAll(res.alerts)
                    unreadAlertCount = res.unreadCount
                }
            } catch (_: UnauthorizedException) {
            } finally {
                alertsLoading = false
            }
        }
    }

    fun markAlertRead(alertId: String) {
        val idx = alerts.indexOfFirst { it.id == alertId }
        if (idx >= 0 && !alerts[idx].read) {
            alerts[idx] = alerts[idx].copy(read = true)
            unreadAlertCount = alerts.count { !it.read }
        }
        if (userEmail != null) {
            viewModelScope.launch {
                try {
                    withAuthRetry { token ->
                        FeedApi.markAlertRead(baseUrl, token, alertId)
                    }
                } catch (_: UnauthorizedException) {
                }
            }
        }
    }

    fun markAllAlertsRead() {
        for (i in alerts.indices) {
            if (!alerts[i].read) {
                alerts[i] = alerts[i].copy(read = true)
            }
        }
        unreadAlertCount = 0
        if (userEmail != null) {
            viewModelScope.launch {
                try {
                    withAuthRetry { token ->
                        FeedApi.markAllAlertsRead(baseUrl, token)
                    }
                } catch (_: UnauthorizedException) {
                }
            }
        }
    }

    private fun resetLocalUserPreferences() {
        batchSize = DEFAULT_BATCH_SIZE
        loadOnStart = false
        showDiagnostics = true
        debugMode = false
        selectedFeeds = null
        customFeeds = emptyList()
        filteringRules = emptyList()
        defaultRuleAction = "allow"
        webhookEnabled = false
        webhookUrl = ""
        prefs.edit()
            .remove("batchSize")
            .remove("loadOnStart")
            .remove("showDiagnostics")
            .remove("debugMode")
            .remove("selectedFeeds")
            .remove("customFeedsJson")
            .remove("filteringRulesJson")
            .remove("defaultRuleAction")
            .remove("personalizationEnabled")
            .remove("personalizationPrompt")
            .remove("alertsEnabled")
            .remove("alertPrompt")
            .remove("alertRulesJson")
            .remove("webhookEnabled")
            .remove("webhookUrl")
            .apply()
    }

    fun onSignedIn(email: String, displayName: String?, idToken: String? = null) {
        val previousEmail = userEmail
        if (previousEmail != null && !previousEmail.equals(email, ignoreCase = true)) {
            resetLocalUserPreferences()
            articles.clear()
            alerts.clear()
            unreadAlertCount = 0
            seen.clear()
            started = false
            done = false
            error = null
        }
        userEmail = email
        userDisplayName = displayName
        userIdToken = idToken
        authError = null
        pendingReAuth = false
        pendingLoadOnAuth = false
        prefs.edit()
            .putString("userEmail", email)
            .putString("userDisplayName", displayName)
            .putString("userIdToken", idToken)
            .apply()

        // Fetch cloud preferences from Firestore & register FCM device token
        if (!idToken.isNullOrBlank()) {
            viewModelScope.launch {
                try {
                    registerCurrentFcmToken(idToken)
                    val cloudPrefs = FeedApi.fetchPreferences(baseUrl, idToken)
                    if (cloudPrefs != null) {
                        filteringRules = cloudPrefs.filteringRules
                        defaultRuleAction = cloudPrefs.defaultRuleAction
                        webhookEnabled = cloudPrefs.webhookEnabled
                        webhookUrl = cloudPrefs.webhookUrl
                        customFeeds = cloudPrefs.customFeeds
                        selectedFeeds = cloudPrefs.selectedFeeds
                        batchSize = cloudPrefs.batchSize
                        loadOnStart = cloudPrefs.loadOnStart
                        showDiagnostics = cloudPrefs.showDiagnostics
                        debugMode = cloudPrefs.debugMode
                        prefs.edit().apply {
                            putString("filteringRulesJson", FeedApi.encodeFilterRules(cloudPrefs.filteringRules))
                            putString("defaultRuleAction", cloudPrefs.defaultRuleAction)
                            putBoolean("webhookEnabled", cloudPrefs.webhookEnabled)
                            putString("webhookUrl", cloudPrefs.webhookUrl)
                            putString("customFeedsJson", FeedApi.encodeCustomFeeds(cloudPrefs.customFeeds))
                            if (cloudPrefs.selectedFeeds != null) {
                                putStringSet("selectedFeeds", cloudPrefs.selectedFeeds)
                            } else {
                                remove("selectedFeeds")
                            }
                            putInt("batchSize", cloudPrefs.batchSize)
                            putBoolean("loadOnStart", cloudPrefs.loadOnStart)
                            putBoolean("showDiagnostics", cloudPrefs.showDiagnostics)
                            putBoolean("debugMode", cloudPrefs.debugMode)
                            remove("personalizationEnabled")
                            remove("personalizationPrompt")
                            remove("alertsEnabled")
                            remove("alertPrompt")
                            remove("alertRulesJson")
                        }.apply()
                    }
                    refreshAlerts()
                    if (loadOnStart) {
                        load()
                    }
                } catch (_: UnauthorizedException) {
                    handleExpiredSession("Sign-in token was rejected. Please sign in again.")
                }
            }
        } else if (loadOnStart) {
            load()
        }
    }

    fun onSignedOut(context: Context) {
        val previousIdToken = userIdToken
        val previousFcmToken = prefs.getString("fcmToken", null)
        userEmail = null
        userDisplayName = null
        userIdToken = null
        authError = null
        job?.cancel()
        articles.clear()
        alerts.clear()
        unreadAlertCount = 0
        seen.clear()
        started = false
        loading = false
        done = false
        error = null
        resetLocalUserPreferences()
        prefs.edit()
            .remove("userEmail")
            .remove("userDisplayName")
            .remove("userIdToken")
            .apply()
        viewModelScope.launch {
            if (!previousIdToken.isNullOrBlank() && !previousFcmToken.isNullOrBlank()) {
                FeedApi.unregisterFcmToken(baseUrl, previousIdToken, previousFcmToken)
            }
            com.boilerplate.contentfirewall.auth.GoogleAuthManager.signOut(context)
        }
    }

    fun setAuthFailure(message: String) {
        authError = message
    }

    fun clearAuthFailure() {
        authError = null
    }

    // Device locale region (e.g. IN from en-IN) stands in for location; no permission needed.
    private fun clientRegion(): String? =
        java.util.Locale.getDefault().country.takeIf { it.length == 2 && it.all(Char::isLetter) }

    fun toggleFilter(name: String) {
        if (!activeFilters.remove(name)) activeFilters.add(name)
    }

    fun load() {
        if (userEmail == null) return
        job?.cancel()
        sessionId++
        articles.clear()
        seen.clear()
        offset = 0
        done = false
        error = null
        loading = false
        started = true
        sessionHint = hintText.trim()
        sessionBatchSize = batchSize
        sessionFeeds = selectedFeeds?.toSet()
        filtered = sessionHint.isNotEmpty() || filteringRules.any { it.enabled } || defaultRuleAction == "deny"
        loadNextPage()
    }

    fun retry() {
        if (userEmail == null || !started || loading) return
        done = false
        loadNextPage()
    }

    fun loadNextPage() {
        if (userEmail == null || !started || loading || done) return
        loading = true
        error = null
        val id = sessionId
        val pageSize = sessionBatchSize
        job = viewModelScope.launch {
            try {
                val count = withAuthRetry { token ->
                    FeedApi.streamPage(
                        baseUrl = baseUrl,
                        limit = pageSize,
                        offset = offset,
                        hint = sessionHint,
                        region = clientRegion(),
                        feeds = sessionFeeds,
                        idToken = token,
                    ) { a ->
                        withContext(Dispatchers.Main) {
                            // The feed can shift between pages, so skip articles already shown.
                            if (id == sessionId && seen.add(a.link)) articles.add(a)
                        }
                    }
                }
                if (id == sessionId) {
                    offset += pageSize
                    // The feed has ended if fewer articles than requested were returned
                    if (count < pageSize || offset >= 200) done = true
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (_: UnauthorizedException) {
                // Re-auth was cancelled or failed; user has been routed back to SignInScreen.
            } catch (e: Exception) {
                if (id == sessionId) {
                    error = e.message ?: e.javaClass.simpleName
                    done = true
                }
            } finally {
                if (id == sessionId) loading = false
            }
        }
    }
}
