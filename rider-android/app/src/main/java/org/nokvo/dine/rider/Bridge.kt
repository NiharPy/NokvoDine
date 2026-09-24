package org.nokvo.dine.rider

import android.webkit.JavascriptInterface

/**
 * The only thing the web page can ask the app to do.
 *
 * ⚠️ `addJavascriptInterface` EXPOSES THIS TO WHATEVER THE WEBVIEW HAS LOADED,
 * which is why `MainActivity` refuses to load anything but this deployment's
 * own host and sends every other link to the system browser. Without that rule,
 * any page the rider could be navigated to could start a location service on
 * their phone. The narrowness of this class is the second half of the defence:
 * it starts and stops one service and reports that it exists. It cannot read a
 * position, and it cannot be asked where the rider is.
 */
class Bridge(private val activity: MainActivity) {

    /** Lets the page tell whether it is running inside the app. The web
     *  fallback keeps working when this is absent, which is the whole point of
     *  shipping one link for both. */
    @JavascriptInterface
    fun isNative(): Boolean = true

    /** Version, so a page can refuse a build that is too old to trust. */
    @JavascriptInterface
    fun version(): String = BuildConfig.VERSION_NAME

    /**
     * Begin streaming. Called when the rider taps Start delivery.
     *
     * The token is the one already in the page's URL — there is no second
     * credential, and the server's eight-hour expiry applies unchanged.
     */
    @JavascriptInterface
    fun startTracking(token: String, code: String?) {
        if (token.isBlank()) return
        activity.beginTracking(token, code)
    }

    /** Stop. Called on delivered, on cancelled, and when the link dies. */
    @JavascriptInterface
    fun stopTracking() {
        activity.endTracking()
    }
}
