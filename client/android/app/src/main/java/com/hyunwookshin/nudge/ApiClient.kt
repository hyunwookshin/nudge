package com.hyunwookshin.nudge

import okhttp3.Interceptor
import okhttp3.OkHttpClient
import retrofit2.Retrofit

import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.converter.gson.GsonConverterFactory
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

object ApiClient {
    const val BASE_URL = "https://dock2.hyunwookshin.com"

    private var retrofit: Retrofit? = null


    fun getClient(): Retrofit {
        if (retrofit == null) {
            val trustAllCerts = arrayOf<TrustManager>(object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<out java.security.cert.X509Certificate>?, authType: String?) {}
                override fun checkServerTrusted(chain: Array<out java.security.cert.X509Certificate>?, authType: String?) {}
                override fun getAcceptedIssuers(): Array<java.security.cert.X509Certificate> = arrayOf()
            })

            val sslContext = SSLContext.getInstance("SSL")
            sslContext.init(null, trustAllCerts, java.security.SecureRandom())

            // bodies are logged, but never a session or agent token
            val logging = HttpLoggingInterceptor { message ->
                when {
                    message.contains("nudge_pt_") -> {}
                    message.length > 4000 -> HttpLoggingInterceptor.Logger.DEFAULT.log("(${message.length} characters, not logged)")
                    else -> HttpLoggingInterceptor.Logger.DEFAULT.log(message)
                }
            }.apply {
                level = HttpLoggingInterceptor.Level.BODY
                redactHeader("X-Nudge-Token")
            }

            val authInterceptor = okhttp3.Interceptor { chain ->
                val token = AuthStore.getToken(App.instance)
                val req = if (!token.isNullOrBlank()) {
                    chain.request().newBuilder()
                        .addHeader("X-Nudge-Token", token)
                        .build()
                } else {
                    chain.request()
                }
                val response = chain.proceed(req)
                // the server no longer accepts this login (expired or replaced): sign out
                val path = req.url.encodedPath
                if (response.code == 401 && !token.isNullOrBlank() && path != "/login" && path != "/signup") {
                    SessionEvents.expired()
                }
                response
            }

            val client = OkHttpClient.Builder()
                .addInterceptor(authInterceptor)
                .addInterceptor(logging)
                .sslSocketFactory(sslContext.socketFactory, trustAllCerts[0] as X509TrustManager)
                .hostnameVerifier(HostnameVerifier { _, _ -> true })
                .build()

            retrofit = Retrofit.Builder()
                .baseUrl(BASE_URL)
                .client(client)
                .addConverterFactory(GsonConverterFactory.create())
                .build()
        }
        return retrofit!!
    }
}
