package com.boilerplate.contentfirewall

import com.boilerplate.contentfirewall.auth.GoogleAuthManager
import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class JwtExpiryTest {
    private fun fakeJwt(payloadJson: String): String {
        val enc = Base64.getUrlEncoder().withoutPadding()
        val header = enc.encodeToString("""{"alg":"RS256","typ":"JWT"}""".toByteArray(Charsets.UTF_8))
        val payload = enc.encodeToString(payloadJson.toByteArray(Charsets.UTF_8))
        return "$header.$payload.signature"
    }

    @Test
    fun decodesValidFutureTokenAsNotExpired() {
        val now = 1_800_000_000L
        val exp = now + 3600L
        val token = fakeJwt("""{"sub":"123","email":"user@example.com","exp":$exp}""")

        assertEquals(exp, GoogleAuthManager.decodeJwtExpirationSeconds(token))
        assertFalse(GoogleAuthManager.isTokenExpired(token, nowEpochSeconds = now))
    }

    @Test
    fun treatsTokenWithinSkewOrPastAsExpired() {
        val now = 1_800_000_000L
        val almostExpired = fakeJwt("""{"sub":"123","exp":${now + 30L}}""")
        val pastExpired = fakeJwt("""{"sub":"123","exp":${now - 10L}}""")

        assertTrue(GoogleAuthManager.isTokenExpired(almostExpired, nowEpochSeconds = now, skewSeconds = 60L))
        assertTrue(GoogleAuthManager.isTokenExpired(pastExpired, nowEpochSeconds = now, skewSeconds = 60L))
    }

    @Test
    fun treatsMissingOrMalformedTokensAsExpired() {
        assertNull(GoogleAuthManager.decodeJwtExpirationSeconds(null))
        assertNull(GoogleAuthManager.decodeJwtExpirationSeconds(""))
        assertNull(GoogleAuthManager.decodeJwtExpirationSeconds("not-a-jwt"))
        assertNull(GoogleAuthManager.decodeJwtExpirationSeconds(fakeJwt("""{"sub":"123"}""")))

        assertTrue(GoogleAuthManager.isTokenExpired(null))
        assertTrue(GoogleAuthManager.isTokenExpired("not.a.valid!jwt"))
        assertTrue(GoogleAuthManager.isTokenExpired(fakeJwt("""{"sub":"123"}""")))
    }
}
