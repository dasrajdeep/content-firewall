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
) {
    // Without a filter every article that didn't error counts as matched.
    fun isMatched(filtered: Boolean): Boolean = if (filtered) matches == true else error == null
}

val SENTIMENTS = listOf("positive", "neutral", "negative")

// Only items matching the effective filter (personalization and/or search filter) are shown.
// Selected sentiments (if any) are ORed together.
fun passesFilters(article: Article, filtered: Boolean, activeSentiments: Set<String>): Boolean {
    val matchesCriteria = article.isMatched(filtered)
    return matchesCriteria && (activeSentiments.isEmpty() || article.sentiment in activeSentiments)
}
