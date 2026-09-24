package org.nokvo.dine.rider

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.location.Location
import android.os.Build
import android.os.IBinder
import android.os.Looper
import android.util.Log
import androidx.core.app.NotificationCompat
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import org.json.JSONObject
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * The reason this app exists: a rider's position, streamed while the phone is
 * in their pocket.
 *
 * ⚠️ WHAT A FOREGROUND SERVICE BUYS, AND WHAT IT COSTS. Android suspends
 * ordinary work when the screen locks — that is what silently broke the web
 * page and left the diner watching a marker frozen at the kitchen. A foreground
 * service is the platform's exchange: show the rider a permanent notification
 * they can see and dismiss the app from, and in return the process is exempt
 * from Doze and from battery optimisation. The notification is not a nuisance
 * to be minimised; it is the consent that makes the rest legal and honest.
 *
 * ⚠️ IT POSTS TO THE ENDPOINT THAT ALREADY EXISTS. `/api/track/run/{token}/ping`
 * validates the coordinates, drops a fix vaguer than two kilometres, and refuses
 * anything for a run that is not under way. None of that moves into this app —
 * a rider's phone is not where a privacy boundary should be enforced, and the
 * server has to hold the line for the web page anyway.
 */
class TrackingService : Service() {

    companion object {
        private const val TAG = "NokvoTracking"
        private const val CHANNEL = "delivery"
        private const val NOTIFICATION_ID = 1

        const val ACTION_START = "org.nokvo.dine.rider.START"
        const val ACTION_STOP = "org.nokvo.dine.rider.STOP"
        const val EXTRA_TOKEN = "token"
        const val EXTRA_CODE = "code"

        /** How often a position is asked for. The server keeps far less than
         *  this — the diner's trail is bounded to twelve points — so this is
         *  chosen for how smoothly the marker moves, not for storage. */
        private const val INTERVAL_MS = 10_000L
        private const val FASTEST_MS = 5_000L

        /** Below this, a "movement" is GPS noise from a parked bike. */
        private const val DISPLACEMENT_M = 20f

        fun start(context: Context, token: String, code: String?) {
            val intent = Intent(context, TrackingService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_TOKEN, token)
                putExtra(EXTRA_CODE, code)
            }
            // `startForegroundService` obliges us to call `startForeground`
            // within a few seconds or the system kills the process with an
            // ANR — which is why the notification is built before anything
            // else in `onStartCommand`.
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.startService(
                Intent(context, TrackingService::class.java).apply { action = ACTION_STOP }
            )
        }
    }

    private val client by lazy { LocationServices.getFusedLocationProviderClient(this) }
    private val queue by lazy { PingQueue(this) }
    private val network = Executors.newSingleThreadExecutor()

    private var token: String? = null
    private var code: String? = null
    private var listening = false

    private val callback = object : LocationCallback() {
        override fun onLocationResult(result: LocationResult) {
            val fix = result.lastLocation ?: return
            val live = token ?: return
            // ⚠️ THE WRITE GOES ON THE EXECUTOR TOO, NOT JUST THE SEND. This
            // callback is delivered on the main looper, so enqueuing here put a
            // SQLite insert and a trim on the main thread every ten seconds for
            // the length of a delivery — the shape of an ANR on a cheap phone
            // under load, which is most of the fleet. The executor is single
            // threaded, so moving the write into it preserves the order the
            // trail has to be drawn in.
            network.execute {
                queue.add(live, fix.latitude, fix.longitude, fix.accuracy)
                drain()
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopTracking()
            return START_NOT_STICKY
        }

        val given = intent?.getStringExtra(EXTRA_TOKEN)
        if (given.isNullOrBlank()) {
            // Restarted by the system with no extras and nothing remembered:
            // there is no trip to track, so do not sit in the notification
            // shade pretending otherwise.
            if (token == null) {
                stopSelf()
                return START_NOT_STICKY
            }
        } else {
            token = given
            code = intent.getStringExtra(EXTRA_CODE)
        }

        startForeground(NOTIFICATION_ID, notification())
        listen()

        // ⚠️ REDELIVER, NOT STICKY. `START_STICKY` restarts with a null intent,
        // which for this service means a foreground notification with no token
        // behind it. `START_REDELIVER_INTENT` hands back the intent that
        // started it, so a process killed for memory resumes the same trip.
        return START_REDELIVER_INTENT
    }

    private fun listen() {
        if (listening) return
        val request = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, INTERVAL_MS)
            .setMinUpdateIntervalMillis(FASTEST_MS)
            .setMinUpdateDistanceMeters(DISPLACEMENT_M)
            .setWaitForAccurateLocation(false)
            .build()
        try {
            client.requestLocationUpdates(request, callback, Looper.getMainLooper())
            listening = true
        } catch (denied: SecurityException) {
            // The permission was revoked while the trip was live. Nothing to
            // do here but stop cleanly — the rider is told by the page.
            Log.w(TAG, "location permission is not granted", denied)
            stopTracking()
        }
    }

    private fun stopTracking() {
        if (listening) {
            client.removeLocationUpdates(callback)
            listening = false
        }
        token?.let { queue.clear(it) }
        token = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    /**
     * Send everything queued, oldest first, stopping at the first failure.
     *
     * ⚠️ ONE AT A TIME AND IN ORDER, rather than a batch. The endpoint takes one
     * position per call — it is the same one the web page uses — and a trail
     * delivered out of order draws the rider's path backwards.
     */
    private fun drain() {
        val pending = queue.peek(50)
        for (fix in pending) {
            when (send(fix)) {
                Sent.OK -> queue.drop(fix.id)
                // ⚠️ 404 MEANS THE TRIP IS OVER OR THE LINK IS DEAD, and it is
                // the only answer worth acting on. Retrying it forever would
                // leave a foreground service running on a rider's phone after
                // they got home — the exact overreach the server's own expiry
                // rule exists to prevent.
                Sent.GONE -> {
                    Log.i(TAG, "server no longer knows this delivery; stopping")
                    android.os.Handler(Looper.getMainLooper()).post { stopTracking() }
                    return
                }
                Sent.RETRY -> return
            }
        }
    }

    private enum class Sent { OK, RETRY, GONE }

    private fun send(fix: PingQueue.Fix): Sent {
        val url = URL(
            "${BuildConfig.NOKVO_BASE_URL}/api/track/run/${fix.token}/ping"
        )
        var connection: HttpURLConnection? = null
        return try {
            connection = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 15_000
                readTimeout = 15_000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
            }
            val body = JSONObject().apply {
                put("lat", fix.lat)
                put("lng", fix.lng)
                if (fix.accuracy != null) put("accuracy", fix.accuracy.toDouble())
            }.toString()
            OutputStreamWriter(connection.outputStream).use { it.write(body) }

            when (val status = connection.responseCode) {
                in 200..299 -> Sent.OK
                404 -> Sent.GONE
                // 429 is the rate limiter, 5xx is ours. Both are worth keeping
                // the fix for; the next drain will carry it.
                else -> {
                    Log.w(TAG, "ping refused: HTTP $status")
                    Sent.RETRY
                }
            }
        } catch (offline: Exception) {
            // No signal. The whole point of the queue.
            Sent.RETRY
        } finally {
            connection?.disconnect()
        }
    }

    private fun notification(): Notification {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL,
                getString(R.string.channel_name),
                // LOW: permanent and visible, but it must not buzz a phone on
                // a handlebar mount every time the service restarts.
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = getString(R.string.channel_description)
                setShowBadge(false)
            }
            manager.createNotificationChannel(channel)
        }

        val reopen = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_IMMUTABLE,
        )

        return NotificationCompat.Builder(this, CHANNEL)
            .setContentTitle(getString(R.string.tracking_title))
            .setContentText(getString(R.string.tracking_body, code ?: ""))
            .setSmallIcon(R.drawable.ic_stat_tracking)
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(reopen)
            .build()
    }

    override fun onDestroy() {
        if (listening) client.removeLocationUpdates(callback)
        network.shutdown()
        super.onDestroy()
    }
}
