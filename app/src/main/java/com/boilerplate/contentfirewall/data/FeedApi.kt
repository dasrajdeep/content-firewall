package com.boilerplate.contentfirewall.data

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.job
import kotlinx.coroutines.withContext
import org.json.JSONObject

data class FeedOption(val id: String, val name: String)
data class FeedCatalog(val feeds: List<FeedOption>, val defaults: Set<String>)

data class UserPreferences(
    val personalizationEnabled: Boolean,
    val personalizationPrompt: String,
    val selectedFeeds: Set<String>?,
    val batchSize: Int,
    val loadOnStart: Boolean,
    val showDiagnostics: Boolean,
    val debugMode: Boolean,
)

object FeedApi {
    suspend fun fetchPreferences(baseUrl: String, idToken: String?): UserPreferences? = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) return@withContext null
        val conn = URL("${baseUrl.trimEnd('/')}/api/preferences").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        try {
            if (conn.responseCode != 200) return@withContext null
            val json = JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
            val feedsJson = json.optJSONArray("selectedFeeds")
            val feeds = if (feedsJson != null) (0 until feedsJson.length()).map { feedsJson.getString(it) }.toSet() else null
            UserPreferences(
                personalizationEnabled = json.optBoolean("personalizationEnabled", false),
                personalizationPrompt = json.optString("personalizationPrompt", ""),
                selectedFeeds = feeds,
                batchSize = json.optInt("batchSize", 5),
                loadOnStart = json.optBoolean("loadOnStart", false),
                showDiagnostics = json.optBoolean("showDiagnostics", true),
                debugMode = json.optBoolean("debugMode", false),
            )
        } catch (_: Exception) {
            null
        } finally {
            conn.disconnect()
        }
    }

    suspend fun savePreferences(baseUrl: String, idToken: String?, prefs: UserPreferences): Boolean = withContext(Dispatchers.IO) {
        if (idToken.isNullOrBlank()) return@withContext false
        val conn = URL("${baseUrl.trimEnd('/')}/api/preferences").openConnection() as HttpURLConnection
        conn.connectTimeout = 5_000
        conn.readTimeout = 5_000
        conn.requestMethod = "PUT"
        conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8")
        conn.setRequestProperty("Authorization", "Bearer $idToken")
        conn.doOutput = true
        try {
            val payload = JSONObject().apply {
                put("personalizationEnabled", prefs.personalizationEnabled)
                put("personalizationPrompt", prefs.personalizationPrompt)
                put("batchSize", prefs.batchSize)
                put("loadOnStart", prefs.loadOnStart)
                put("showDiagnostics", prefs.showDiagnostics)
                put("debugMode", prefs.debugMode)
                if (prefs.selectedFeeds != null) {
                    put("selectedFeeds", org.json.JSONArray(prefs.selectedFeeds))
                }
            }
            conn.outputStream.bufferedWriter(Charsets.UTF_8).use { it.write(payload.toString()) }
            conn.responseCode == 200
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
            if (conn.responseCode != 200) throw IOException("Server returned ${conn.responseCode}")
            val json = JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
            val items = json.getJSONArray("feeds")
            val defaults = json.getJSONArray("default")
            FeedCatalog(
                (0 until items.length()).map { index -> items.getJSONObject(index).let { FeedOption(it.getString("id"), it.getString("name")) } },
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
    )
}
