package com.boilerplate.contentfirewall

import com.boilerplate.contentfirewall.data.FeedApi
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CustomFeedIdTest {
    @Test
    fun customFeedIdIsDeterministicAndMatchesBackendFormat() {
        val id1 = FeedApi.customFeedIdFor("https://news.example.com/feed/")
        val id2 = FeedApi.customFeedIdFor("  https://news.example.com/feed/  ")
        assertEquals(id1, id2)
        assertTrue(id1.startsWith("custom_"))
        assertEquals("custom_".length + 12, id1.length)
    }
}
