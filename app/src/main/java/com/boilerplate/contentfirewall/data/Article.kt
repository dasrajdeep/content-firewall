package com.boilerplate.contentfirewall.data

data class Article(
    val title: String,
    val link: String,
    val published: String,
    val source: String,
    val textSource: String,
    val sentiment: String?,
    val score: Double?,
    val rationale: String?,
    val summary: String?,
    val image: String?,
    val matches: Boolean?,
    val error: String?,
    val fetchMs: Long,
    val cached: Boolean,
    val llmMs: Long,
    val feedFetchMs: Long? = null,
    val decisionMs: Long? = null,
    val summaryMs: Long? = null,
    val filterAction: String? = null,
    val matchedRuleName: String? = null,
    val matchedRulePriority: Int? = null,
) {
    // Denied articles are always hidden. Otherwise, without an active filter every non-error article matches.
    fun isMatched(filtered: Boolean): Boolean {
        if (filterAction == "deny") return false
        return if (filtered) matches == true else error == null
    }
}

val SENTIMENTS = listOf("positive", "neutral", "negative")

// Only items allowed/alerted by the filtering rules (and matching any search filter) are shown.
// Selected sentiments (if any) are ORed together.
fun passesFilters(article: Article, filtered: Boolean, activeSentiments: Set<String>): Boolean {
    val matchesCriteria = article.isMatched(filtered)
    return matchesCriteria && (activeSentiments.isEmpty() || article.sentiment in activeSentiments)
}
