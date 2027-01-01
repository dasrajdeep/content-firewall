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
import com.boilerplate.contentfirewall.data.AlertItem
import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.CustomFeed
import com.boilerplate.contentfirewall.data.FeedApi
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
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
    var personalizationEnabled by mutableStateOf(prefs.getBoolean("personalizationEnabled", false))
        private set
    var personalizationPrompt by mutableStateOf(prefs.getString("personalizationPrompt", "") ?: "")
        private set
    var alertsEnabled by mutableStateOf(prefs.getBoolean("alertsEnabled", false))
        private set
    var alertPrompt by mutableStateOf(prefs.getString("alertPrompt", "") ?: "")
        private set
    var userEmail by mutableStateOf(prefs.getString("userEmail", null))
        private set
    var userDisplayName by mutableStateOf(prefs.getString("userDisplayName", null))
        private set
    var userIdToken by mutableStateOf(prefs.getString("userIdToken", null))
        private set
    var authError by mutableStateOf<String?>(null)
        private set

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

    init {
        if (userEmail != null && loadOnStart) {
            load()
        }
    }

    fun updateSettings(
        newBatchSize: Int,
        newLoadOnStart: Boolean,
        newShowDiagnostics: Boolean,
        newDebugMode: Boolean,
        newFeeds: Set<String>?,
        newPersonalizationEnabled: Boolean,
        newPersonalizationPrompt: String,
        newAlertsEnabled: Boolean = alertsEnabled,
        newAlertPrompt: String = alertPrompt,
        newCustomFeeds: List<CustomFeed> = customFeeds,
    ): Boolean {
        val clampedBatchSize = newBatchSize.coerceIn(1, 50)
        val trimmedAlertPrompt = newAlertPrompt.trim()
        val normalizedCustomFeeds = newCustomFeeds.distinctBy { it.url.trim() }.take(25)
        val normalizedFeeds = (newFeeds.orEmpty() + "google").toSet()
        batchSize = clampedBatchSize
        loadOnStart = newLoadOnStart
        showDiagnostics = newShowDiagnostics
        debugMode = newDebugMode
        selectedFeeds = normalizedFeeds
        customFeeds = normalizedCustomFeeds
        personalizationEnabled = newPersonalizationEnabled
        personalizationPrompt = newPersonalizationPrompt.trim()
        alertsEnabled = newAlertsEnabled
        alertPrompt = trimmedAlertPrompt
        prefs.edit()
            .remove("baseUrl")
            .putInt("batchSize", clampedBatchSize)
            .remove("useCache")
            .putBoolean("loadOnStart", newLoadOnStart)
            .putBoolean("showDiagnostics", newShowDiagnostics)
            .putBoolean("debugMode", newDebugMode)
            .putStringSet("selectedFeeds", normalizedFeeds)
            .putString("customFeedsJson", FeedApi.encodeCustomFeeds(normalizedCustomFeeds))
            .putBoolean("personalizationEnabled", newPersonalizationEnabled)
            .putString("personalizationPrompt", personalizationPrompt)
            .putBoolean("alertsEnabled", newAlertsEnabled)
            .putString("alertPrompt", trimmedAlertPrompt)
            .apply()

        // Sync with Firestore in background if logged in
        if (!userIdToken.isNullOrBlank()) {
            val token = userIdToken
            val region = clientRegion()
            viewModelScope.launch {
                // Ensure FCM device token is registered before PUT /api/preferences triggers alert evaluation
                if (newAlertsEnabled) {
                    registerCurrentFcmToken(token)
                }
                FeedApi.savePreferences(
                    baseUrl = baseUrl,
                    idToken = token,
                    prefs = com.boilerplate.contentfirewall.data.UserPreferences(
                        personalizationEnabled = newPersonalizationEnabled,
                        personalizationPrompt = newPersonalizationPrompt.trim(),
                        selectedFeeds = normalizedFeeds,
                        batchSize = clampedBatchSize,
                        loadOnStart = newLoadOnStart,
                        showDiagnostics = newShowDiagnostics,
                        debugMode = newDebugMode,
                        alertsEnabled = newAlertsEnabled,
                        alertPrompt = trimmedAlertPrompt,
                        region = region,
                        customFeeds = normalizedCustomFeeds,
                    ),
                )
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
        val token = userIdToken
        if (token.isNullOrBlank()) return
        viewModelScope.launch {
            registerCurrentFcmToken(token)
        }
    }

    fun refreshAlerts() {
        val token = userIdToken
        if (token.isNullOrBlank() || alertsLoading) return
        alertsLoading = true
        viewModelScope.launch {
            try {
                val res = FeedApi.fetchAlerts(baseUrl, token)
                if (res != null) {
                    alerts.clear()
                    alerts.addAll(res.alerts)
                    unreadAlertCount = res.unreadCount
                }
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
        val token = userIdToken
        if (!token.isNullOrBlank()) {
            viewModelScope.launch {
                FeedApi.markAlertRead(baseUrl, token, alertId)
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
        val token = userIdToken
        if (!token.isNullOrBlank()) {
            viewModelScope.launch {
                FeedApi.markAllAlertsRead(baseUrl, token)
            }
        }
    }

    fun onSignedIn(email: String, displayName: String?, idToken: String? = null) {
        userEmail = email
        userDisplayName = displayName
        userIdToken = idToken
        authError = null
        prefs.edit()
            .putString("userEmail", email)
            .putString("userDisplayName", displayName)
            .putString("userIdToken", idToken)
            .apply()

        // Fetch cloud preferences from Firestore & register FCM device token
        if (!idToken.isNullOrBlank()) {
            viewModelScope.launch {
                registerCurrentFcmToken(idToken)
                val cloudPrefs = FeedApi.fetchPreferences(baseUrl, idToken)
                if (cloudPrefs != null) {
                    personalizationEnabled = cloudPrefs.personalizationEnabled
                    personalizationPrompt = cloudPrefs.personalizationPrompt
                    alertsEnabled = cloudPrefs.alertsEnabled
                    alertPrompt = cloudPrefs.alertPrompt
                    customFeeds = cloudPrefs.customFeeds
                    batchSize = cloudPrefs.batchSize
                    loadOnStart = cloudPrefs.loadOnStart
                    showDiagnostics = cloudPrefs.showDiagnostics
                    debugMode = cloudPrefs.debugMode
                    if (cloudPrefs.selectedFeeds != null) {
                        selectedFeeds = cloudPrefs.selectedFeeds
                    }
                    prefs.edit()
                        .putBoolean("personalizationEnabled", cloudPrefs.personalizationEnabled)
                        .putString("personalizationPrompt", cloudPrefs.personalizationPrompt)
                        .putBoolean("alertsEnabled", cloudPrefs.alertsEnabled)
                        .putString("alertPrompt", cloudPrefs.alertPrompt)
                        .putString("customFeedsJson", FeedApi.encodeCustomFeeds(cloudPrefs.customFeeds))
                        .putInt("batchSize", cloudPrefs.batchSize)
                        .putBoolean("loadOnStart", cloudPrefs.loadOnStart)
                        .putBoolean("showDiagnostics", cloudPrefs.showDiagnostics)
                        .putBoolean("debugMode", cloudPrefs.debugMode)
                        .apply()
                }
                refreshAlerts()
                if (loadOnStart) {
                    load()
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
        customFeeds = emptyList()
        unreadAlertCount = 0
        seen.clear()
        started = false
        loading = false
        done = false
        error = null
        prefs.edit()
            .remove("userEmail")
            .remove("userDisplayName")
            .remove("userIdToken")
            .remove("customFeedsJson")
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

    fun computeEffectiveHint(searchHint: String = hintText): String {
        val p = if (personalizationEnabled) personalizationPrompt.trim() else ""
        val q = searchHint.trim()
        return when {
            p.isNotEmpty() && q.isNotEmpty() -> "$p; specifically: $q"
            p.isNotEmpty() -> p
            else -> q
        }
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
        sessionHint = computeEffectiveHint()
        sessionBatchSize = batchSize
        sessionFeeds = selectedFeeds?.toSet()
        filtered = sessionHint.isNotEmpty()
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
        val token = userIdToken
        job = viewModelScope.launch {
            try {
                val count = FeedApi.streamPage(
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
                if (id == sessionId) {
                    offset += pageSize
                    // The feed has ended if fewer articles than requested were returned
                    if (count < pageSize || offset >= 200) done = true
                }
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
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
