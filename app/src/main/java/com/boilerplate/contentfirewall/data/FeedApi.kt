package com.boilerplate.contentfirewall.data

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.job
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

class UnauthorizedException(message: String = "Server returned 401") : IOException(message)

data class CustomFeed(
    val id: String,
    val name: String,
    val url: String,
)

data class FilterRule(
    val id: String,
    val priority: Int,
    val name: String,
    val action: String = "allow",
    val prompt: String,
    val enabled: Boolean = true,
    val feeds: List<String> = emptyList(),
    val threshold: Double = 0.75,
    val channels: List<String> = emptyList(),
)

data class FeedOption(
    val id: String,
    val name: String,
    val url: String? = null,
    val isCustom: Boolean = false,
)
data class FeedCatalog(val feeds: List<FeedOption>, val defaults: Set<String>)

data class UserPreferences(
    val selectedFeeds: Set<String>?,
    val batchSize: Int,
    val loadOnStart: Boolean,
    val showDiagnostics: Boolean,
    val debugMode: Boolean,
    val filteringRules: List<FilterRule> = emptyList(),
    val defaultRuleAction: String = "allow",
    val webhookEnabled: Boolean = false,
    val webhookUrl: String = "",
    val region: String? = null,
    val customFeeds: List<CustomFeed> = emptyList(),
)

data class AlertItem(
    val id: String,
    val title: String,
    val link: String,
    val source: String,
    val published: String,
    val summary: String?,
    val sentiment: String?,
    val score: Double?,
    val prompt: String,
    val createdAt: String,
    val read: Boolean,
    val rulePriority: Int? = null,
    val ruleName: String? = null,
    val ruleAction: String? = null,
)

data class AlertsResponse(
    val alerts: List<AlertItem>,
    val unreadCount: Int,
)

object FeedApi {
    val VALID_FILTER_ACTIONS = setOf("allow", "deny", "alert")

    fun customFeedIdFor(url: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(url.trim().toByteArray(Charsets.UTF_8))
        val hex = digest.joinToString("") { "%02x".format(it) }
        return "custom_${hex.take(12)}"
    }

    fun filterRuleIdFor(priority: Int, action: String, prompt: String): String {
        val raw = "$priority|${action.trim().lowercase()}|${prompt.trim().lowercase()}"
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        val hex = digest.joinToString("") { "%02x".format(it) }
        return "rule_${hex.take(10)}"
    }

    fun alertRuleIdFor(priority: Int, action: String, prompt: String): String =
        filterRuleIdFor(priority, action, prompt)

    fun normalizeDefaultAction(raw: String?): String =
        raw?.trim()?.lowercase()?.takeIf { it in VALID_FILTER_ACTIONS } ?: "allow"

    internal fun encodeFilterRules(rules: List<FilterRule>): String {
        val arr = JSONArray()
        for (rule in rules.sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })) {
            val normalizedAction = rule.action.trim().lowercase().takeIf { it in VALID_FILTER_ACTIONS } ?: "allow"
            val effectiveChannels = if (normalizedAction == "alert") {
                rule.channels.ifEmpty { listOf("fcm", "webhook") }
            } else {
                emptyList()
            }
            arr.put(
                JSONObject().apply {
                    put("id", rule.id)
                    put("priority", rule.priority)
                    put("name", rule.name)
                    put("action", normalizedAction)
                    put("prompt", rule.prompt)
                    put("enabled", rule.enabled)
                    put("feeds", JSONArray(rule.feeds))
                    put("threshold", rule.threshold)
                    put("channels", JSONArray(effectiveChannels))
                },
            )
        }
        return arr.toString()
    }

    internal fun decodeFilterRules(rawJson: String?, legacyAlertMode: Boolean = false): List<FilterRule> {
        if (rawJson.isNullOrBlank()) return emptyList()
        return try {
            parseFilterRulesArray(JSONArray(rawJson), legacyAlertMode = legacyAlertMode)
        } catch (_: Exception) {
            emptyList()
        }
    }

    private fun parseFilterRulesArray(arr: JSONArray?, legacyAlertMode: Boolean = false): List<FilterRule> {
        if (arr == null) return emptyList()
        val result = mutableListOf<FilterRule>()
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val prompt = obj.optString("prompt").trim()
            if (prompt.isEmpty()) continue
            val priority = obj.optInt("priority", (i + 1) * 10).coerceIn(1, 9999)
            val rawAction = obj.optString("action", "allow").trim().lowercase()
            val action = when {
                legacyAlertMode && rawAction == "allow" -> "alert"
                rawAction == "inbox" -> "alert"
                rawAction in VALID_FILTER_ACTIONS -> rawAction
                else -> "allow"
            }
            val id = obj.optString("id").trim().ifEmpty { filterRuleIdFor(priority, action, prompt) }
            val name = obj.optString("name").trim().ifEmpty { "Rule #$priority" }
            val enabled = obj.optBoolean("enabled", true)
            val feedsArr = obj.optJSONArray("feeds")
            val feeds = if (feedsArr != null) (0 until feedsArr.length()).map { feedsArr.getString(it) } else emptyList()
            val threshold = obj.optDouble("threshold", 0.75).coerceIn(0.1, 0.99)
            val chArr = obj.optJSONArray("channels")
            val channels = if (action == "alert") {
                if (rawAction == "inbox") {
                    emptyList()
                } else if (chArr != null) {
                    (0 until chArr.length()).map { chArr.getString(it) }
                } else {
                    listOf("fcm", "webhook")
                }
            } else {
                emptyList()
            }
            result.add(
                FilterRule(
                    id = id,
                    priority = priority,
                    name = name,
                    action = action,
                    prompt = prompt,
                    enabled = enabled,
                    feeds = feeds,
                    threshold = threshold,
                    channels = channels,
                ),
            )
        }
        return result.sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
    }

    internal fun encodeCustomFeeds(feeds: List<CustomFeed>): String {
        val arr = JSONArray()
        for (feed in feeds) {
            arr.put(
                JSONObject().apply {
                    put("id", feed.id)
                    put("name", feed.name)
                    put("url", feed.url)
                },
            )
        }
        return arr.toString()
    }

    internal fun decodeCustomFeeds(rawJson: String?): List<CustomFeed> {
        if (rawJson.isNullOrBlank()) return emptyList()
        return try {
            val arr = JSONArray(rawJson)
            parseCustomFeedsArray(arr)
        } catch (_: Exception) {
            emptyList()
        }
    }

    private fun parseCustomFeedsArray(arr: JSONArray?): List<CustomFeed> {
        if (arr == null) return emptyList()
        val result = mutableListOf<CustomFeed>()
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val url = obj.optString("url").trim()
            if (url.isEmpty()) continue
            val id = obj.optString("id").trim().ifEmpty { customFeedIdFor(url) }
            val name = obj.optString("name").trim().ifEmpty { url }
            result.add(CustomFeed(id = id, name = name, url = url))
        }
        return result
    }

    internal fun parsePreferences(json: JSONObject): UserPreferences {
        val feedsJson = json.optJSONArray("selectedFeeds")
        val feeds = if (feedsJson != null) {
            (0 until feedsJson.length()).map { feedsJson.getString(it) }.toSet()
        } else {
            null
        }
        val regionVal = if (json.isNull("region")) null else json.optString("region").takeIf { it.isNotBlank() }
        val customFeeds = parseCustomFeedsArray(json.optJSONArray("customFeeds"))

        var filteringRules = parseFilterRulesArray(json.optJSONArray("filteringRules"))
        var defaultRuleAction = normalizeDefaultAction(
            if (json.isNull("defaultRuleAction")) null else json.optString("defaultRuleAction"),
        )

        // Backwards-compatible migration if server returned an unmigrated legacy document
        if (filteringRules.isEmpty() && !json.has("filteringRules")) {
            val migrated = mutableListOf<FilterRule>()
            if (json.optBoolean("alertsEnabled", false)) {
                val legacyAlertRules = parseFilterRulesArray(json.optJSONArray("alertRules"), legacyAlertMode = true)
                if (legacyAlertRules.isNotEmpty()) {
                    migrated.addAll(legacyAlertRules)
                } else {
                    val legacyPrompt = json.optString("alertPrompt", "").trim()
                    if (legacyPrompt.isNotEmpty()) {
                        migrated.add(
                            FilterRule(
                                id = filterRuleIdFor(100, "alert", legacyPrompt),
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
            if (json.optBoolean("personalizationEnabled", false)) {
                val pPrompt = json.optString("personalizationPrompt", "").trim()
                if (pPrompt.isNotEmpty()) {
                    val prio = ((migrated.maxOfOrNull { it.priority } ?: 100) + 100).coerceAtMost(9999)
                    migrated.add(
                        FilterRule(
                            id = filterRuleIdFor(prio, "allow", pPrompt),
                            priority = prio,
                            name = "Personalization",
                            action = "allow",
                            prompt = pPrompt,
                        ),
                    )
                    defaultRuleAction = "deny"
                }
            }
            filteringRules = migrated.sortedWith(compareBy<FilterRule> { it.priority }.thenBy { it.id })
        }

        return UserPreferences(
            selectedFeeds = feeds,
            batchSize = json.optInt("batchSize", 5),
            loadOnStart = json.optBoolean("loadOnStart", false),
            showDiagnostics = json.optBoolean("showDiagnostics", true),
            debugMode = json.optBoolean("debugMode", false),
            filteringRules = filteringRules,
            defaultRuleAction = defaultRuleAction,
            webhookEnabled = json.optBoolean("webhookEnabled", false),
            webhookUrl = json.optString("webhookUrl", ""),
            region = regionVal,
            customFeeds = customFeeds,
        )
    }

    internal fun parseAlertItem(o: JSONObject): AlertItem = AlertItem(
        id = o.optString("id"),
        title = o.optString("title"),
        link = o.optString("link"),
        source = o.optString("source"),
        published = o.optString("published"),
        summary = o.str("summary"),
        sentiment = o.str("sentiment"),
        score = if (o.isNull("score")) null else o.optDouble("score"),
        prompt = o.optString("prompt"),
        createdAt = o.optString("createdAt"),
        read = o.optBoolean("read", false),
        rulePriority = if (o.isNull("rulePriority")) null else o.optInt("rulePriority"),
        ruleName = o.str("ruleName"),
        ruleAction = o.str("ruleAction"),
    )

    internal fun parseAlertsResponse(json: JSONObject): AlertsResponse {
        val arr = json.optJSONArray("alerts")
        val items = if (arr != null) {
            (0 until arr.length()).map { parseAlertItem(arr.getJSONObject(it)) }
        } else {
            emptyList()
        }
        val unread = json.optInt("unreadCount", items.count { !it.read })
        return AlertsResponse(items, unread)
    }

    suspend fun fetchPreferences(baseUrl: String, idToken: String?): UserPreferences? = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        val conn = URL("${baseUrl.trimEnd('/')}/api/preferences").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        try {
            if (conn.responseCode == 401) throw UnauthorizedException()
            if (conn.responseCode != 200) return@withContext null
            val json = JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
            parsePreferences(json)
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            null
        } finally {
            conn.disconnect()
        }
    }

    suspend fun savePreferences(baseUrl: String, idToken: String?, prefs: UserPreferences): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        val conn = URL("${baseUrl.trimEnd('/')}/api/preferences").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 10_000
        conn.requestMethod = "PUT"
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8")
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        conn.doOutput = true
        try {
            val payload = JSONObject().apply {
                put("batchSize", prefs.batchSize)
                put("loadOnStart", prefs.loadOnStart)
                put("showDiagnostics", prefs.showDiagnostics)
                put("debugMode", prefs.debugMode)
                put("filteringRules", JSONArray(encodeFilterRules(prefs.filteringRules)))
                put("defaultRuleAction", normalizeDefaultAction(prefs.defaultRuleAction))
                put("webhookEnabled", prefs.webhookEnabled)
                put("webhookUrl", prefs.webhookUrl)
                put(
                    "customFeeds",
                    JSONArray().apply {
                        for (cf in prefs.customFeeds) {
                            put(
                                JSONObject().apply {
                                    put("id", cf.id)
                                    put("name", cf.name)
                                    put("url", cf.url)
                                },
                            )
                        }
                    },
                )
                if (!prefs.region.isNullOrBlank()) {
                    put("region", prefs.region)
                }
                if (prefs.selectedFeeds != null) {
                    put("selectedFeeds", org.json.JSONArray(prefs.selectedFeeds))
                }
            }
            conn.outputStream.bufferedWriter(Charsets.UTF_8).use { it.write(payload.toString()) }
            if (conn.responseCode == 401) throw UnauthorizedException()
            conn.responseCode == 200
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            false
        } finally {
            conn.disconnect()
        }
    }

    suspend fun registerFcmToken(baseUrl: String, idToken: String?, fcmToken: String): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        if (fcmToken.isBlank()) return@withContext false
        val conn = URL("${baseUrl.trimEnd('/')}/api/devices/fcm-token").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.requestMethod = "POST"
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8")
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        conn.doOutput = true
        try {
            val payload = JSONObject().apply {
                put("token", fcmToken)
                put("platform", "android")
            }
            conn.outputStream.bufferedWriter(Charsets.UTF_8).use { it.write(payload.toString()) }
            if (conn.responseCode == 401) throw UnauthorizedException()
            conn.responseCode == 200
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            false
        } finally {
            conn.disconnect()
        }
    }

    suspend fun unregisterFcmToken(baseUrl: String, idToken: String?, fcmToken: String): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank() || fcmToken.isBlank()) return@withContext false
        val encoded = URLEncoder.encode(fcmToken, "UTF-8")
        val conn = URL("${baseUrl.trimEnd('/')}/api/devices/fcm-token?token=$encoded").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.requestMethod = "DELETE"
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        try {
            conn.responseCode == 200
        } catch (_: Exception) {
            false
        } finally {
            conn.disconnect()
        }
    }

    suspend fun fetchAlerts(baseUrl: String, idToken: String?, limit: Int = 50): AlertsResponse? = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        val conn = URL("${baseUrl.trimEnd('/')}/api/alerts?limit=$limit").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 10_000
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        try {
            if (conn.responseCode == 401) throw UnauthorizedException()
            if (conn.responseCode != 200) return@withContext null
            val json = JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
            parseAlertsResponse(json)
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            null
        } finally {
            conn.disconnect()
        }
    }

    suspend fun markAlertRead(baseUrl: String, idToken: String?, alertId: String): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        if (alertId.isBlank()) return@withContext false
        val encoded = URLEncoder.encode(alertId, "UTF-8")
        val conn = URL("${baseUrl.trimEnd('/')}/api/alerts/$encoded/read").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.requestMethod = "POST"
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        conn.doOutput = true
        try {
            conn.outputStream.use { }
            if (conn.responseCode == 401) throw UnauthorizedException()
            conn.responseCode == 200
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            false
        } finally {
            conn.disconnect()
        }
    }

    suspend fun markAllAlertsRead(baseUrl: String, idToken: String?): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) throw UnauthorizedException("Missing ID token")
        val conn = URL("${baseUrl.trimEnd('/')}/api/alerts/read-all").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.requestMethod = "POST"
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        conn.doOutput = true
        try {
            conn.outputStream.use { }
            if (conn.responseCode == 401) throw UnauthorizedException()
            conn.responseCode == 200
        } catch (e: UnauthorizedException) {
            throw e
        } catch (_: Exception) {
            false
        } finally {
            conn.disconnect()
        }
    }

    suspend fun fetchFeeds(baseUrl: String, idToken: String? = null): FeedCatalog = withContext(Dispatchers.IO) {
        val conn = URL("${baseUrl.trimEnd('/')}/api/feeds").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        if (!idToken.isNullOrBlank()) {
            conn.setRequestProperty("Authorization", "Bearer $idToken")
        }
        try {
            if (conn.responseCode == 401) throw UnauthorizedException()
            if (conn.responseCode != 200) throw IOException("Server returned ${conn.responseCode}")
            val json = JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
            val items = json.getJSONArray("feeds")
            val defaults = json.getJSONArray("default")
            FeedCatalog(
                (0 until items.length()).map { index ->
                    items.getJSONObject(index).let {
                        FeedOption(
                            id = it.getString("id"),
                            name = it.getString("name"),
                            url = if (it.isNull("url")) null else it.optString("url").takeIf { u -> u.isNotBlank() },
                            isCustom = it.optBoolean("custom", false),
                        )
                    }
                },
                (0 until defaults.length()).map { defaults.getString(it) }.toSet(),
            )
        } finally {
            conn.disconnect()
        }
    }

    /** Streams one page of NDJSON results and returns how many articles the server sent. */
    suspend fun streamPage(
        baseUrl: String,
        limit: Int,
        offset: Int,
        hint: String,
        region: String?,
        feeds: Set<String>?,
        idToken: String? = null,
        onArticle: suspend (Article) -> Unit,
    ): Int = withContext(Dispatchers.IO) {
        val query = buildString {
            append("limit=$limit&offset=$offset")
            if (hint.isNotBlank()) append("&hint=").append(URLEncoder.encode(hint.trim(), "UTF-8"))
            if (!region.isNullOrBlank()) append("&region=").append(URLEncoder.encode(region, "UTF-8"))
            if (feeds != null) append("&feeds=").append(URLEncoder.encode(feeds.sorted().joinToString(","), "UTF-8"))
        }
        val conn = URL("${baseUrl.trimEnd('/')}/api/articles?$query").openConnection() as HttpURLConnection
        conn.connectTimeout = 10_000
        // The model can take minutes per article, so allow long gaps between lines.
        conn.readTimeout = 10 * 60_000
        if (!idToken.isNullOrBlank()) {
            conn.setRequestProperty("Authorization", "Bearer $idToken")
        }
        // Closing the socket is the only way to interrupt a blocking read on cancellation.
        val handle = currentCoroutineContext().job.invokeOnCompletion { conn.disconnect() }
        try {
            if (conn.responseCode == 401) throw UnauthorizedException()
            if (conn.responseCode != 200) throw IOException("Server returned ${conn.responseCode}")
            var count = 0
            conn.inputStream.bufferedReader(Charsets.UTF_8).use { reader ->
                while (true) {
                    val line = reader.readLine() ?: break
                    val trimmed = line.trim()
                    if (trimmed.isEmpty() || trimmed.startsWith(":")) continue
                    val json = JSONObject(trimmed)
                    if (json.has("fatal")) throw IOException(json.getString("fatal"))
                    count++
                    onArticle(parse(json))
                }
            }
            count
        } catch (e: IOException) {
            currentCoroutineContext().ensureActive()
            throw e
        } finally {
            handle.dispose()
            conn.disconnect()
        }
    }

    private fun JSONObject.str(key: String): String? = if (isNull(key)) null else getString(key)

    private fun parse(o: JSONObject) = Article(
        title = o.optString("title"),
        link = o.optString("link"),
        published = o.optString("published"),
        source = o.optString("source"),
        textSource = o.optString("text_source"),
        sentiment = o.str("sentiment"),
        score = if (o.isNull("score")) null else o.getDouble("score"),
        rationale = o.str("rationale"),
        summary = o.str("summary"),
        image = o.str("image"),
        matches = if (o.isNull("matches")) null else o.getBoolean("matches"),
        error = o.str("error"),
        fetchMs = o.optLong("fetch_ms"),
        cached = o.optBoolean("cached"),
        llmMs = o.optLong("llm_ms"),
        feedFetchMs = if (o.isNull("feed_fetch_ms")) null else o.optLong("feed_fetch_ms"),
        decisionMs = if (o.isNull("decision_ms")) null else o.optLong("decision_ms"),
        summaryMs = if (o.isNull("summary_ms")) null else o.optLong("summary_ms"),
        filterAction = o.str("filter_action"),
        matchedRuleName = o.str("matched_rule_name"),
        matchedRulePriority = if (o.isNull("matched_rule_priority")) null else o.optInt("matched_rule_priority"),
    )
}
