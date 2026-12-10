package com.hyunwookshin.nudge

import android.os.Handler
import android.os.Looper

/**
 * The server rejected the saved login (HTTP 401 on a request sent with the session token): the
 * session expired or was replaced. ApiClient reports it; MainActivity signs the user out.
 */
object SessionEvents {
    var onExpired: (() -> Unit)? = null
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var pending = false

    /** Called from OkHttp threads; several failing requests at once sign out only once. */
    fun expired() {
        if (pending) return
        pending = true
        main.post {
            pending = false
            onExpired?.invoke()
        }
    }
}
