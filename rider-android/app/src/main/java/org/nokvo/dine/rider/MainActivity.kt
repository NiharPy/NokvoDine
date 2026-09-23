package org.nokvo.dine.rider

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.webkit.GeolocationPermissions
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.LinearLayout
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat

/**
 * The rider's whole interface, which is the web page you already deployed.
 *
 * ⚠️ A WEBVIEW RATHER THAN A REBUILT UI, AND THAT IS THE DESIGN. Everything a
 * rider does — the ticket, the address, Start delivery, Mark delivered, the
 * feedback the kitchen sees — already exists at `/r/<token>` and is already
 * maintained. Rewriting it natively would be a second interface to keep in step
 * with the first, for no gain: the one thing the web cannot do is stream a
 * position from a locked phone, and that is the only thing this app adds.
 *
 * ⚠️ THE WEBVIEW IS PINNED TO ONE HOST. `Bridge` is exposed to whatever is
 * loaded here, so anything that is not this deployment's own origin is handed
 * to the system browser instead. A `tel:` link still dials, a courier's
 * tracking page still opens — just not in here, and not with a bridge attached.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var web: WebView
    private lateinit var noLink: LinearLayout

    /** Remembered so the permission result can resume what the page asked for. */
    private var pendingToken: String? = null
    private var pendingCode: String? = null

    private var geolocationOrigin: String? = null
    private var geolocationCallback: GeolocationPermissions.Callback? = null

    companion object {
        private const val ASK_LOCATION = 11
        private const val ASK_NOTIFICATIONS = 12
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        web = findViewById(R.id.web)
        noLink = findViewById(R.id.noLink)

        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            setGeolocationEnabled(true)
            mediaPlaybackRequiresUserGesture = false
        }

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest,
            ): Boolean {
                val url = request.url
                if (url.host == BuildConfig.NOKVO_HOST) return false
                // Anything else — a courier's page, a phone number, a map —
                // belongs to the system, not to a WebView holding a bridge.
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, url)) }
                return true
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onGeolocationPermissionsShowPrompt(
                origin: String,
                callback: GeolocationPermissions.Callback,
            ) {
                // The page still uses `watchPosition` while it is in front of
                // the rider; the service is what covers the pocket. Both need
                // the same Android permission, so it is asked for once.
                if (hasLocation()) {
                    callback.invoke(origin, true, false)
                    return
                }
                geolocationOrigin = origin
                geolocationCallback = callback
                askForLocation()
            }
        }

        web.addJavascriptInterface(Bridge(this), "NokvoRider")

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })

        askForNotifications()
        open(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        open(intent)
    }

    /** The delivery link, or the instruction screen when there is not one. */
    private fun open(intent: Intent?) {
        val link = intent?.data
        val path = link?.path
        if (link != null && link.host == BuildConfig.NOKVO_HOST &&
            path != null && path.startsWith("/r/") && path.length > 3
        ) {
            noLink.visibility = View.GONE
            web.visibility = View.VISIBLE
            web.loadUrl(link.toString())
            return
        }

        // Opened from the launcher. There is no token, so there is nothing to
        // show and nothing to track — say so rather than loading a 404.
        web.visibility = View.GONE
        noLink.visibility = View.VISIBLE
    }

    // ------------------------------------------------------------- the bridge

    fun beginTracking(token: String, code: String?) {
        pendingToken = token
        pendingCode = code
        if (!hasLocation()) {
            askForLocation()
            return
        }
        TrackingService.start(this, token, code)
    }

    fun endTracking() {
        pendingToken = null
        pendingCode = null
        TrackingService.stop(this)
    }

    // -------------------------------------------------------- the permissions

    private fun hasLocation(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
            PackageManager.PERMISSION_GRANTED

    private fun askForLocation() {
        ActivityCompat.requestPermissions(
            this,
            arrayOf(
                Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION,
            ),
            ASK_LOCATION,
        )
    }

    private fun askForNotifications() {
        // ⚠️ NOT COSMETIC. From API 33 a denied notification permission means
        // the foreground service has no visible notification, and a foreground
        // service without one is refused by the platform. Asked up front, long
        // before the rider taps Start, so the refusal is not what breaks a
        // delivery already under way.
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        ) return
        ActivityCompat.requestPermissions(
            this,
            arrayOf(Manifest.permission.POST_NOTIFICATIONS),
            ASK_NOTIFICATIONS,
        )
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != ASK_LOCATION) return

        val granted = grantResults.isNotEmpty() &&
            grantResults[0] == PackageManager.PERMISSION_GRANTED

        // Release whichever half of the page was waiting on this.
        geolocationCallback?.invoke(geolocationOrigin ?: "", granted, false)
        geolocationCallback = null
        geolocationOrigin = null

        val token = pendingToken
        if (granted && token != null) {
            TrackingService.start(this, token, pendingCode)
        }
    }

    override fun onDestroy() {
        // ⚠️ THE SERVICE IS NOT STOPPED HERE. Closing the page is not finishing
        // the delivery — it is a rider putting the phone away, which is the
        // case this app was written for. Only `stopTracking`, a 404 from the
        // server, or a revoked permission end the stream.
        web.removeJavascriptInterface("NokvoRider")
        super.onDestroy()
    }
}
