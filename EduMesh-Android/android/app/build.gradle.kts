import java.util.Properties
import org.gradle.api.GradleException

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android plugin.
    id("dev.flutter.flutter-gradle-plugin")
}

val releaseSigningPropertiesFile = rootProject.file("key.properties")
val releaseSigningProperties = Properties().apply {
    if (releaseSigningPropertiesFile.isFile) {
        releaseSigningPropertiesFile.inputStream().use { load(it) }
    }
}
fun releaseSigningProperty(name: String): String? =
    releaseSigningProperties.getProperty(name)?.trim()?.takeIf { it.isNotEmpty() }

val releaseStorePath = releaseSigningProperty("storeFile")
val releaseStoreFile = releaseStorePath?.let { file(it) }
val releaseStorePassword = releaseSigningProperty("storePassword")
val releaseKeyAlias = releaseSigningProperty("keyAlias")
val releaseKeyPassword = releaseSigningProperty("keyPassword")
val hasProductionReleaseSigning =
    releaseStoreFile?.isFile == true &&
        releaseStorePassword != null &&
        releaseKeyAlias != null &&
        releaseKeyPassword != null

android {
    namespace = "com.edumesh.android"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        isCoreLibraryDesugaringEnabled = true
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    // Extract native libs at install time, matching the old
    // android:extractNativeLibs="true" manifest flag. AGP 9 rejects the manifest
    // attribute; this keeps older Android installs working.
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    defaultConfig {
        // Set a unique Application ID for this app.
        applicationId = "com.edumesh.android"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (hasProductionReleaseSigning) {
            create("productionRelease") {
                storeFile = releaseStoreFile
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            signingConfig = if (hasProductionReleaseSigning) {
                signingConfigs.getByName("productionRelease")
            } else {
                null
            }
        }
    }
}

// Kotlin bytecode stays at Java 17 for older Android runtimes.
kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

// Keep debug/profile builds usable on developer machines, but never emit a
// release variant signed by the Android debug key or left unsigned.
gradle.taskGraph.whenReady {
    val releaseVariantRequested = allTasks.any { task ->
        task.project == project && task.name.contains("Release", ignoreCase = true)
    }
    if (releaseVariantRequested && !hasProductionReleaseSigning) {
        throw GradleException(
            "Production release signing is required. Configure android/key.properties " +
                "using android/key.properties.example."
        )
    }
}

// Release ships ARM only (target phones); flutter_webrtc's AAR otherwise packs
// x86/x86_64 libjingle (~15 MB) that pushes the APK past the 25 MB budget.
// Debug keeps x86_64 for the emulator.
androidComponents {
    onVariants(selector().withBuildType("release")) { variant ->
        variant.packaging.jniLibs.excludes.addAll("lib/x86/**", "lib/x86_64/**")
    }
}

dependencies {
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.1.5")
}

flutter {
    source = "../.."
}
