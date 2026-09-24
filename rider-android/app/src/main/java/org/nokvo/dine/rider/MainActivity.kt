package org.nokvo.dine.rider

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.webkit.GeolocationPermissions
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AlertDialog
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
    private lateinit var noLink: View
    private lateinit var linkInput: EditText
    private lateinit var linkError: TextView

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
        linkInput = findViewById(R.id.linkInput)
        linkError = findViewById(R.id.linkError)
        findViewById<Button>(R.id.openLink).setOnClickListener { openPastedLink() }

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

    /**
     * A link the rider pasted, because Android would not hand one over.
     *
     * ⚠️ VALIDATED AGAINST THE SAME HOST THE WEBVIEW IS PINNED TO. This is a
     * text box that decides what gets loaded into a WebView holding a native
     * bridge, so anything that is not this deployment's own `/r/` link is
     * refused rather than "tried".
     */
    private fun openPastedLink() {
        val typed = linkInput.text.toString().trim()
        val parsed = runCatching { Uri.parse(typed) }.getOrNull()
        if (parsed == null || !isDeliveryLink(parsed)) {
            linkError.setText(R.string.paste_bad)
            linkError.visibility = View.VISIBLE
            return
        }
        linkError.visibility = View.GONE
        show(parsed)
    }

    private fun isDeliveryLink(link: Uri): Boolean {
        val path = link.path
        return link.scheme == "https" &&
            link.host == BuildConfig.NOKVO_HOST &&
            path != null && path.startsWith("/r/") && path.length > 3
    }

    private fun show(link: Uri) {
        noLink.visibility = View.GONE
        web.visibility = View.VISIBLE
        web.loadUrl(link.toString())
    }

    /** The delivery link, or the instruction screen when there is not one. */
    private fun open(intent: Intent?) {
        val link = intent?.data
        if (link != null && isDeliveryLink(link)) {
            show(link)
            return
        }

        // Opened from the launcher. There is no token, so there is nothing to
        // show and nothing to track — say so rather than loading a 404.
        web.visibility = View.GONE
        noLink.visibility = View.VISIBLE
    }

    // ------------------------------------------------------------- the bridge

    /**
     * ⚠️ `runOnUiThread` IS NOT DEFENSIVE CLUTTER — WITHOUT IT THIS CRASHES.
     * `addJavascriptInterface` binds its object on the WebView's own private
     * thread, and every `@JavascriptInterface` method is invoked there rather
     * than on the main looper. Both things this does are main-thread-only:
     * `ActivityCompat.requestPermissions` misbehaves off it, and
     * `AlertDialog.show()` throws `CalledFromWrongThreadException` outright.
     *
     * So the first tap of "Start delivery" inside the app would have taken the
     * app down — and it compiles, installs, launches and passes every
     * structural check. That is the third time in this app that the thing which
     * would have failed was invisible to everything except running it.
     */
    fun beginTracking(token: String, code: String?) = runOnUiThread {
        pendingToken = token
        pendingCode = code
        if (!hasLocation()) {
            askForLocation()
        } else {
            TrackingService.start(this, token, code)
            askAboutBattery()
        }
    }

    /**
     * ⚠️ A FOREGROUND SERVICE IS NOT ACTUALLY UNKILLABLE IN THIS MARKET.
     * Android's contract says Doze will not touch it; MIUI, ColorOS, FuntouchOS
     * and Realme UI make their own rules and kill it anyway unless the app is
     * exempted. Those ROMs are most of what an Indian delivery rider carries,
     * which makes this the difference between the design working and the design
     * being right on paper.
     *
     * Asked once, after the trip has started, so the prompt lands when it is
     * obviously about the thing the rider just did — and never again if they
     * decline, because a permission dialog on every delivery is how an app gets
     * uninstalled.
     */
    private fun askAboutBattery() {
        val power = getSystemService(Context.POWER_SERVICE) as android.os.PowerManager
        if (power.isIgnoringBatteryOptimizations(packageName)) return

        val asked = getSharedPreferences("rider", MODE_PRIVATE)
        if (asked.getBoolean("battery_asked", false)) return
        asked.edit().putBoolean("battery_asked", true).apply()

        // An activity that is finishing cannot host a dialog; the rider may have
        // backed out between the tap and this running.
        if (isFinishing || isDestroyed) return

        AlertDialog.Builder(this)
            .setTitle(R.string.battery_title)
            .setMessage(R.string.battery_body)
            .setPositiveButton(R.string.battery_allow) { _, _ ->
                // ⚠️ THE SETTINGS SCREEN, NOT THE DIRECT-ASK INTENT. Play bans
                // `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` for all but a short
                // list of app types, and a location-sharing delivery app is not
                // clearly on it. Sending the rider to the standard settings
                // screen asks for exactly the same exemption with none of that
                // risk.
                runCatching {
                    startActivity(
                        Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
                    )
                }
            }
            .setNegativeButton(R.string.battery_later, null)
            .show()
    }

    /** Same thread rule as `beginTracking`. */
    fun endTracking() = runOnUiThread {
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
