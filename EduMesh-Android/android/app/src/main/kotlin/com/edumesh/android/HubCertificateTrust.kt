package com.edumesh.android

import java.io.ByteArrayInputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Locale
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509ExtendedTrustManager
import javax.net.ssl.X509TrustManager

internal object HubCertificateTrust {
    @Synchronized
    fun install(pinnedHost: String, pinnedPem: String) {
        val host = requireNotNull(normalizeHost(pinnedHost)?.takeIf { it.isNotEmpty() }) {
            "Pinned hub host is empty"
        }

        val factory = CertificateFactory.getInstance("X.509")
        val certificates = factory.generateCertificates(
            ByteArrayInputStream(pinnedPem.toByteArray(StandardCharsets.UTF_8))
        ).filterIsInstance<X509Certificate>()
        if (certificates.isEmpty()) {
            throw CertificateException("Pinned hub PEM contains no X.509 certificates")
        }

        val hubKeyStore = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
            load(null, null)
            certificates.forEachIndexed { index, certificate ->
                setCertificateEntry("hub-$index", certificate)
            }
        }
        val platformTrust = trustManagerFor(null)
        val hubTrust = trustManagerFor(hubKeyStore)
        val context = SSLContext.getInstance("TLS").apply {
            init(null, arrayOf(HostScopedHubTrustManager(platformTrust, hubTrust, host)), null)
        }
        // Hostname verification remains enabled; hub chains require the saved CA.
        HttpsURLConnection.setDefaultSSLSocketFactory(context.socketFactory)
    }

    private fun trustManagerFor(keyStore: KeyStore?): X509TrustManager {
        val factory = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
        factory.init(keyStore)
        return factory.trustManagers.filterIsInstance<X509TrustManager>().firstOrNull()
            ?: throw IllegalStateException("No X.509 trust manager is available")
    }

    private fun normalizeHost(host: String?): String? =
        host?.trim()?.trimEnd('.')?.lowercase(Locale.ROOT)

    private class HostScopedHubTrustManager(
        private val platform: X509TrustManager,
        private val hub: X509TrustManager,
        private val pinnedHost: String,
    ) : X509ExtendedTrustManager() {
        override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) {
            platform.checkClientTrusted(chain, authType)
        }

        override fun checkServerTrusted(chain: Array<out X509Certificate>, authType: String) {
            platform.checkServerTrusted(chain, authType)
        }

        override fun checkClientTrusted(
            chain: Array<out X509Certificate>,
            authType: String,
            socket: Socket,
        ) {
            checkPlatformClient(chain, authType, socket)
        }

        override fun checkServerTrusted(
            chain: Array<out X509Certificate>,
            authType: String,
            socket: Socket,
        ) {
            if (socketHost(socket) == pinnedHost) {
                hub.checkServerTrusted(chain, authType)
            } else {
                checkPlatformServer(chain, authType, socket)
            }
        }

        override fun checkClientTrusted(
            chain: Array<out X509Certificate>,
            authType: String,
            engine: SSLEngine,
        ) {
            checkPlatformClient(chain, authType, engine)
        }

        override fun checkServerTrusted(
            chain: Array<out X509Certificate>,
            authType: String,
            engine: SSLEngine,
        ) {
            if (normalizeHost(engine.peerHost) == pinnedHost) {
                hub.checkServerTrusted(chain, authType)
            } else {
                checkPlatformServer(chain, authType, engine)
            }
        }

        override fun getAcceptedIssuers(): Array<X509Certificate> = platform.acceptedIssuers

        private fun checkPlatformClient(
            chain: Array<out X509Certificate>,
            authType: String,
            socket: Socket,
        ) {
            val extended = platform as? X509ExtendedTrustManager
            if (extended != null) extended.checkClientTrusted(chain, authType, socket)
            else platform.checkClientTrusted(chain, authType)
        }

        private fun checkPlatformServer(
            chain: Array<out X509Certificate>,
            authType: String,
            socket: Socket,
        ) {
            val extended = platform as? X509ExtendedTrustManager
            if (extended != null) extended.checkServerTrusted(chain, authType, socket)
            else platform.checkServerTrusted(chain, authType)
        }

        private fun checkPlatformClient(
            chain: Array<out X509Certificate>,
            authType: String,
            engine: SSLEngine,
        ) {
            val extended = platform as? X509ExtendedTrustManager
            if (extended != null) extended.checkClientTrusted(chain, authType, engine)
            else platform.checkClientTrusted(chain, authType)
        }

        private fun checkPlatformServer(
            chain: Array<out X509Certificate>,
            authType: String,
            engine: SSLEngine,
        ) {
            val extended = platform as? X509ExtendedTrustManager
            if (extended != null) extended.checkServerTrusted(chain, authType, engine)
            else platform.checkServerTrusted(chain, authType)
        }

        private fun socketHost(socket: Socket): String? {
            val address = socket.remoteSocketAddress as? InetSocketAddress ?: return null
            return normalizeHost(address.hostString)
        }
    }
}
