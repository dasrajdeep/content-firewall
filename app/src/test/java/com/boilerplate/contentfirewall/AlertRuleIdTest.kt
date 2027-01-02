package com.boilerplate.contentfirewall

import com.boilerplate.contentfirewall.data.FeedApi
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AlertRuleIdTest {
    @Test
    fun filterRuleIdIsDeterministicAndMatchesBackendFormat() {
        val id1 = FeedApi.filterRuleIdFor(10, "ALERT", "  Major Outage ")
        val id2 = FeedApi.filterRuleIdFor(10, "alert", "major outage")
        assertEquals(id1, id2)
        assertTrue(id1.startsWith("rule_"))
        assertEquals("rule_".length + 10, id1.length)
    }

    @Test
    fun defaultActionNormalizesToAllowDenyOrAlert() {
        assertEquals("allow", FeedApi.normalizeDefaultAction(null))
        assertEquals("allow", FeedApi.normalizeDefaultAction("invalid"))
        assertEquals("deny", FeedApi.normalizeDefaultAction("  DENY "))
        assertEquals("alert", FeedApi.normalizeDefaultAction("Alert"))
    }
}
