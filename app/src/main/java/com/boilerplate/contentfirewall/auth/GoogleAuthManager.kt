package com.boilerplate.contentfirewall.auth

import android.content.Context
import androidx.credentials.ClearCredentialStateRequest
import androidx.credentials.CredentialManager
import androidx.credentials.CustomCredential
import androidx.credentials.GetCredentialRequest
import androidx.credentials.exceptions.GetCredentialCancellationException
import androidx.credentials.exceptions.GetCredentialException
import androidx.credentials.exceptions.NoCredentialException
import com.google.android.libraries.identity.googleid.GetGoogleIdOption
import com.google.android.libraries.identity.googleid.GetSignInWithGoogleOption
import com.google.android.libraries.identity.googleid.GoogleIdTokenCredential
import java.security.SecureRandom
import android.util.Base64

data class GoogleUser(
    val idToken: String,
    val email: String,
    val displayName: String?,
    val profilePictureUri: String?,
)

object GoogleAuthManager {

    private const val BASE64_URL_ALPHABET =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    private val EXP_CLAIM_REGEX = Regex(""""exp"\s*:\s*(\d+)""")

    private fun decodeBase64Url(input: String): String? {
        val cleaned = input.trim().trimEnd('=')
        if (cleaned.isEmpty()) return null
        val out = ByteArray((cleaned.length * 3) / 4)
        var outIndex = 0
        var buffer = 0
        var bitsCollected = 0
        for (ch in cleaned) {
            val value = BASE64_URL_ALPHABET.indexOf(ch)
            if (value < 0) return null
            buffer = (buffer shl 6) or value
            bitsCollected += 6
            if (bitsCollected >= 8) {
                bitsCollected -= 8
                if (outIndex < out.size) {
                    out[outIndex++] = ((buffer shr bitsCollected) and 0xFF).toByte()
                }
            }
        }
        return String(out, 0, outIndex, Charsets.UTF_8)
    }

    /** Extracts the JWT `exp` claim (Unix epoch seconds), or null if malformed. */
    fun decodeJwtExpirationSeconds(idToken: String?): Long? {
        if (idToken.isNullOrBlank()) return null
        val parts = idToken.split('.')
        if (parts.size != 3) return null
        val payloadJson = decodeBase64Url(parts[1]) ?: return null
        val match = EXP_CLAIM_REGEX.find(payloadJson) ?: return null
        return match.groupValues[1].toLongOrNull()
    }

    /** Returns true if the token is missing, malformed, expired, or within [skewSeconds] of expiring. */
    fun isTokenExpired(
        idToken: String?,
        nowEpochSeconds: Long = System.currentTimeMillis() / 1000L,
        skewSeconds: Long = 60L,
    ): Boolean {
        val exp = decodeJwtExpirationSeconds(idToken) ?: return true
        return exp - skewSeconds <= nowEpochSeconds
    }

    private fun generateNonce(): String {
        val bytes = ByteArray(32)
        SecureRandom().nextBytes(bytes)
        return Base64.encodeToString(bytes, Base64.NO_WRAP or Base64.URL_SAFE or Base64.NO_PADDING)
    }

    suspend fun signIn(context: Context, serverClientId: String): Result<GoogleUser> {
        val cleanClientId = serverClientId.trim()
        if (cleanClientId.isEmpty()) {
            return Result.failure(
                IllegalStateException("Missing Google Web Client ID. Please set GOOGLE_CLIENT_ID in cloud.config and rebuild.")
            )
        }

        val credentialManager = CredentialManager.create(context)
        val nonce = generateNonce()

        // 1. First attempt with authorized accounts filter
        val authorizedGoogleIdOption = GetGoogleIdOption.Builder()
            .setFilterByAuthorizedAccounts(true)
            .setServerClientId(cleanClientId)
            .setAutoSelectEnabled(true)
            .setNonce(nonce)
            .build()

        val initialRequest = GetCredentialRequest.Builder()
            .addCredentialOption(authorizedGoogleIdOption)
            .build()

        try {
            val response = credentialManager.getCredential(context = context, request = initialRequest)
            return parseCredential(response.credential)
        } catch (_: NoCredentialException) {
            // 2. If no previously authorized accounts, prompt with all accounts on device
        } catch (e: GetCredentialCancellationException) {
            return Result.failure(e)
        } catch (_: GetCredentialException) {
            // Fall back to full prompt
        }

        val fullOption = GetSignInWithGoogleOption.Builder(serverClientId = cleanClientId)
            .setNonce(generateNonce())
            .build()

        val fallbackRequest = GetCredentialRequest.Builder()
            .addCredentialOption(fullOption)
            .build()

        return try {
            val response = credentialManager.getCredential(context = context, request = fallbackRequest)
            parseCredential(response.credential)
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    private fun parseCredential(credential: androidx.credentials.Credential): Result<GoogleUser> {
        if (credential !is CustomCredential) {
            return Result.failure(IllegalArgumentException("Unexpected credential type: ${credential.javaClass.simpleName}"))
        }

        if (credential.type != GoogleIdTokenCredential.TYPE_GOOGLE_ID_TOKEN_CREDENTIAL) {
            return Result.failure(IllegalArgumentException("Unsupported credential type: ${credential.type}"))
        }

        return try {
            val googleIdTokenCredential = GoogleIdTokenCredential.createFrom(credential.data)
            Result.success(
                GoogleUser(
                    idToken = googleIdTokenCredential.idToken,
                    email = googleIdTokenCredential.id,
                    displayName = googleIdTokenCredential.displayName,
                    profilePictureUri = googleIdTokenCredential.profilePictureUri?.toString(),
                )
            )
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun signOut(context: Context) {
        try {
            val credentialManager = CredentialManager.create(context)
            credentialManager.clearCredentialState(ClearCredentialStateRequest())
        } catch (_: Exception) {
        }
    }
}
