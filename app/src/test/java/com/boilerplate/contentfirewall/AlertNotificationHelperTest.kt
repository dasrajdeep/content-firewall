package com.boilerplate.contentfirewall

import com.boilerplate.contentfirewall.notifications.AlertNotificationHelper
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AlertNotificationHelperTest {
    @Test
    fun notificationIdIsPositiveAndNeverCollidesWithSummary() {
        val id1 = AlertNotificationHelper.notificationIdFor("alert-abc")
        val id2 = AlertNotificationHelper.notificationIdFor("alert-xyz")
        assertTrue(id1 > 0)
        assertTrue(id2 > 0)
        assertNotEquals(AlertNotificationHelper.SUMMARY_NOTIFICATION_ID, id1)
        assertNotEquals(AlertNotificationHelper.SUMMARY_NOTIFICATION_ID, id2)
        assertEquals(id1, AlertNotificationHelper.notificationIdFor("alert-abc"))
    }

    @Test
    fun formatBodyCombinesSourceAndSummaryGracefully() {
        assertEquals(
            "Reuters — Chip plant opens in Arizona",
            AlertNotificationHelper.formatBody("Reuters", "Chip plant opens in Arizona"),
        )
        assertEquals(
            "Only summary",
            AlertNotificationHelper.formatBody("  ", "Only summary"),
        )
        assertEquals(
            "Vox",
            AlertNotificationHelper.formatBody("Vox", ""),
        )
        assertEquals(
            "Tap to read article",
            AlertNotificationHelper.formatBody("", ""),
        )
    }
}
