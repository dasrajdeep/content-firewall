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
import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.FeedApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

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
    var personalizationEnabled by mutableStateOf(prefs.getBoolean("personalizationEnabled", false))
        private set
    var personalizationPrompt by mutableStateOf(prefs.getString("personalizationPrompt", "") ?: "")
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
    ): Boolean {
        val clampedBatchSize = newBatchSize.coerceIn(1, 50)
        batchSize = clampedBatchSize
        loadOnStart = newLoadOnStart
        showDiagnostics = newShowDiagnostics
        debugMode = newDebugMode
        selectedFeeds = newFeeds?.toSet()
        personalizationEnabled = newPersonalizationEnabled
        personalizationPrompt = newPersonalizationPrompt.trim()
        prefs.edit()
            .remove("baseUrl")
            .putInt("batchSize", clampedBatchSize)
            .remove("useCache")
            .putBoolean("loadOnStart", newLoadOnStart)
            .putBoolean("showDiagnostics", newShowDiagnostics)
            .putBoolean("debugMode", newDebugMode)
            .putStringSet("selectedFeeds", newFeeds)
            .putBoolean("personalizationEnabled", newPersonalizationEnabled)
            .putString("personalizationPrompt", personalizationPrompt)
            .apply()

        // Sync with Firestore in background if logged in
        if (!userIdToken.isNullOrBlank()) {
            val token = userIdToken
            viewModelScope.launch {
                FeedApi.savePreferences(
                    baseUrl = baseUrl,
                    idToken = token,
                    prefs = com.boilerplate.contentfirewall.data.UserPreferences(
                        personalizationEnabled = newPersonalizationEnabled,
                        personalizationPrompt = newPersonalizationPrompt.trim(),
                        selectedFeeds = newFeeds,
                        batchSize = clampedBatchSize,
                        loadOnStart = newLoadOnStart,
                        showDiagnostics = newShowDiagnostics,
                        debugMode = newDebugMode,
                    ),
                )
            }
        }
        return true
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

        // Fetch cloud preferences from Firestore
        if (!idToken.isNullOrBlank()) {
            viewModelScope.launch {
                val cloudPrefs = FeedApi.fetchPreferences(baseUrl, idToken)
                if (cloudPrefs != null) {
                    personalizationEnabled = cloudPrefs.personalizationEnabled
                    personalizationPrompt = cloudPrefs.personalizationPrompt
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
                        .putInt("batchSize", cloudPrefs.batchSize)
                        .putBoolean("loadOnStart", cloudPrefs.loadOnStart)
                        .putBoolean("showDiagnostics", cloudPrefs.showDiagnostics)
                        .putBoolean("debugMode", cloudPrefs.debugMode)
                        .apply()
                }
                if (loadOnStart) {
                    load()
                }
            }
        } else if (loadOnStart) {
            load()
        }
    }

    fun onSignedOut(context: Context) {
        userEmail = null
        userDisplayName = null
        userIdToken = null
        authError = null
        job?.cancel()
        articles.clear()
        seen.clear()
        started = false
        loading = false
        done = false
        error = null
        prefs.edit()
            .remove("userEmail")
            .remove("userDisplayName")
            .remove("userIdToken")
            .apply()
        viewModelScope.launch {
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
