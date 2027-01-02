plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.google.services)
}

val cloudConfig: Map<String, String> = run {
    val configPath = System.getenv("CLOUD_CONFIG_PATH")
        ?.takeIf { it.isNotBlank() }
        ?.let(::file)
        ?: rootProject.file("cloud.config")
    if (!configPath.isFile) {
        emptyMap()
    } else {
        configPath.readLines(Charsets.UTF_8)
            .map { it.trim() }
            .filter { it.isNotEmpty() && !it.startsWith("#") && '=' in it }
            .associate { line ->
                val idx = line.indexOf('=')
                val key = line.substring(0, idx).trim()
                val rawValue = line.substring(idx + 1).trim()
                val value = if (rawValue.length >= 2 &&
                    ((rawValue.startsWith('"') && rawValue.endsWith('"')) ||
                        (rawValue.startsWith('\'') && rawValue.endsWith('\'')))
                ) {
                    rawValue.substring(1, rawValue.length - 1)
                } else {
                    rawValue
                }
                key to value
            }
    }
}

fun cloudConfigValue(key: String, default: String = ""): String =
    System.getenv(key)?.takeIf { it.isNotBlank() }?.trim()
        ?: cloudConfig[key]?.takeIf { it.isNotBlank() }?.trim()
        ?: default

fun String.asBuildConfigString(): String =
    "\"" + replace("\\", "\\\\").replace("\"", "\\\"") + "\""

android {
    namespace = "com.boilerplate.contentfirewall"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.boilerplate.contentfirewall"
        minSdk = 24
        targetSdk = 34
        versionCode = 5
        versionName = "1.4"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        val defaultBaseUrl = cloudConfigValue("CLOUD_RUN_BASE_URL", "http://10.0.2.2:8000")
        val googleWebClientId = cloudConfigValue("GOOGLE_CLIENT_ID", "").substringBefore(';').trim()
        buildConfigField("String", "DEFAULT_BASE_URL", defaultBaseUrl.asBuildConfigString())
        buildConfigField("String", "GOOGLE_WEB_CLIENT_ID", googleWebClientId.asBuildConfigString())
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = false
            isShrinkResources = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.browser)
    implementation(libs.androidx.credentials)
    implementation(libs.androidx.credentials.play.services.auth)
    implementation(libs.google.identity.googleid)
    implementation(platform(libs.firebase.bom))
    implementation(libs.firebase.analytics)
    implementation(libs.firebase.messaging)
    testImplementation(libs.junit)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)
    androidTestImplementation(libs.androidx.espresso.core)
    androidTestImplementation(libs.androidx.junit)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
    debugImplementation(libs.androidx.compose.ui.tooling)
}