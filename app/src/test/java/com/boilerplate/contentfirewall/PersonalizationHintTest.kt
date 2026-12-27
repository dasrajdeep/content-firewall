package com.boilerplate.contentfirewall

import org.junit.Assert.assertEquals
import org.junit.Test

class PersonalizationHintTest {

    private fun combineHints(
        personalizationEnabled: Boolean,
        personalizationPrompt: String,
        searchQuery: String,
    ): String {
        val p = if (personalizationEnabled) personalizationPrompt.trim() else ""
        val q = searchQuery.trim()
        return when {
            p.isNotEmpty() && q.isNotEmpty() -> "$p; specifically: $q"
            p.isNotEmpty() -> p
            else -> q
        }
    }

    @Test
    fun returnsEmptyWhenBothDisabledOrBlank() {
        assertEquals("", combineHints(false, "", ""))
        assertEquals("", combineHints(true, "", ""))
        assertEquals("", combineHints(false, "technology", ""))
    }

    @Test
    fun returnsPersonalizationOnlyWhenSearchBlank() {
        assertEquals("technology and AI", combineHints(true, "technology and AI", ""))
        assertEquals("technology and AI", combineHints(true, "  technology and AI  ", "   "))
    }

    @Test
    fun returnsSearchOnlyWhenPersonalizationDisabledOrBlank() {
        assertEquals("layoffs", combineHints(false, "technology", "layoffs"))
        assertEquals("layoffs", combineHints(true, "", "layoffs"))
    }

    @Test
    fun returnsCombinedHintWhenBothActive() {
        assertEquals(
            "technology and AI; specifically: layoffs",
            combineHints(true, "technology and AI", "layoffs"),
        )
        assertEquals(
            "space exploration; specifically: Mars rover",
            combineHints(true, " space exploration ", " Mars rover "),
        )
    }
}
