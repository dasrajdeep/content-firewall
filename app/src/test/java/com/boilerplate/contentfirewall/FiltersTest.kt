package com.boilerplate.contentfirewall

import com.boilerplate.contentfirewall.data.Article
import com.boilerplate.contentfirewall.data.passesFilters
import org.junit.Assert.assertEquals
import org.junit.Test

class FiltersTest {
    private fun article(
        sentiment: String?,
        matches: Boolean? = null,
        error: String? = null,
        filterAction: String? = null,
    ) = Article(
        title = "t", link = "l", published = "", source = "", textSource = "article",
        sentiment = sentiment, score = 0.0, rationale = null, summary = null, image = null,
        matches = matches, error = error, fetchMs = 0, cached = false, llmMs = 0,
        filterAction = filterAction,
    )

    @Test
    fun deniedArticlesAreAlwaysHidden() {
        assertEquals(false, passesFilters(article("positive", matches = true, filterAction = "deny"), false, emptySet()))
        assertEquals(false, passesFilters(article("positive", matches = true, filterAction = "deny"), true, emptySet()))
        assertEquals(true, passesFilters(article("positive", matches = true, filterAction = "alert"), true, emptySet()))
    }

    @Test
    fun noFiltersShowsMatchedArticles() {
        assertEquals(true, passesFilters(article("positive"), false, emptySet()))
        assertEquals(false, passesFilters(article(null, error = "x"), false, emptySet()))
    }

    @Test
    fun filteredRequiresArticleToMatch() {
        assertEquals(true, passesFilters(article("positive", matches = true), true, emptySet()))
        assertEquals(false, passesFilters(article("positive", matches = false), true, emptySet()))
        assertEquals(false, passesFilters(article(null, matches = false), true, emptySet()))
    }

    @Test
    fun sentimentsAreOredOnMatchingArticles() {
        val active = setOf("positive", "neutral")
        assertEquals(true, passesFilters(article("neutral", matches = true), true, active))
        assertEquals(true, passesFilters(article("positive", matches = true), true, active))
        assertEquals(false, passesFilters(article("negative", matches = true), true, active))
        assertEquals(false, passesFilters(article("positive", matches = false), true, active))
    }
}
