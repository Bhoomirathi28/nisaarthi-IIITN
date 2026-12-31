package `in`.nisaarthi.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.telephony.SmsManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.util.concurrent.Executors

/**
 * Runs only during a trip. Listens for a deliberate shake even when the app is closed or the
 * screen is locked; on a shake it counts down (with Cancel), then sends the SOS SMS with the
 * location to every emergency contact, with no internet needed, and plays the siren.
 *
 * With a server trip it also checks in every 2 minutes (location, battery, SIM state) over Wi-Fi or
 * mobile data, so the server can alert the contacts if the phone goes silent, and it sends every SOS
 * over the internet as well as by SMS, so an SOS still gets out with no SIM in the phone.
 * During a server trip it also watches the SIM card: if it is taken out (and stays out for 20 s, so a
 * loose tray doesn't count), it checks in at once with "sim": "absent" so the server texts the
 * contacts, then checks in every 30 s for the rest of the trip.
 * Bluetooth (BleSos): after an SOS it broadcasts a beacon for 30 minutes, for a phone with no SIM and
 * no internet; and during the trip it listens for other people's beacons and relays them to the
 * server ("relay": false turns that off).
 * Shake detection can be off ("shake": false) while check-ins still run.
 *
 * Started and stopped by ShakeSosPlugin. Its settings are saved, so Android can restart it.
 */
class ShakeService : Service(), SensorEventListener, LocationListener {

    enum class SosState { IDLE, COUNTDOWN, SENT }

    private lateinit var config: JSONObject
    private lateinit var detector: ShakeDetector
    private lateinit var siren: Siren
    private val handler = Handler(Looper.getMainLooper())
    private var wakeLock: PowerManager.WakeLock? = null
    private var lastFix: Location? = null
    private var secondsLeft = 0
    private val net = Executors.newSingleThreadExecutor()
    private val pending = JSONArray()        // check-in points not yet on the server (main thread only)
    private var lastQueuedFix = 0L
    private var shakeListening = false
    private val checkinLoop = object : Runnable {
        override fun run() {
            checkIn()
            val every = if (simReported) SIM_CHECKIN_MS
                        else (config.optJSONObject("server")?.optLong("checkinEverySec", 120L) ?: 120L) * 1000L
            handler.postDelayed(this, every)
        }
    }

    // ---- SIM watch ----
    private var lastSim: String? = null       // "ready", "absent" or "other"
    private var simGoneAt = 0L                 // when a SIM that was ready went absent
    private var simReported = false
    private var simReceiver: BroadcastReceiver? = null
    private val relayedAt = HashMap<String, Long>()   // beacon code -> when we last relayed it
    private val notifiedAt = HashMap<String, Long>()
    private var beaconUntil = 0L
    private val beaconRefresh = object : Runnable {
        override fun run() {
            if (System.currentTimeMillis() > beaconUntil) return
            val code = config.optString("beacon")
            if (code.isNotEmpty()) {
                val on = BleSos.startBeacon(this@ShakeService, code, lastFix?.latitude, lastFix?.longitude)
                emit("sos", mapOf("beacon" to on))
            }
            handler.postDelayed(this, 60_000)
        }
    }
    private val simWatch = object : Runnable {
        override fun run() {
            checkSim()
            handler.postDelayed(this, SIM_POLL_MS)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        siren = Siren(this)
        createChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> { endTrip("stopped"); return START_NOT_STICKY }
            ACTION_CANCEL_SOS -> { cancelSos(); return START_STICKY }
            ACTION_STOP_SIREN -> { stopSiren(); return START_STICKY }
        }
        // ACTION_START, or Android restarting the service (intent == null): load the saved trip
        val saved = intent?.getStringExtra(EXTRA_CONFIG)?.also { prefs(this).edit().putString(KEY_CONFIG, it).apply() }
            ?: prefs(this).getString(KEY_CONFIG, null)
        if (saved == null) { stopSelf(); return START_NOT_STICKY }
        config = JSONObject(saved)
        if (config.optLong("endAt") in 1..System.currentTimeMillis()) { endTrip("timeout"); return START_NOT_STICKY }

        startInForeground()
        if (!::detector.isInitialized) {
            detector = ShakeDetector(ShakeDetector.Sensitivity.from(config.optString("sensitivity"))) { onShake() }
            listenForLocation()
            scheduleTripEnd()
        } else {
            detector.sensitivity = ShakeDetector.Sensitivity.from(config.optString("sensitivity"))
        }
        if (config.optBoolean("shake", true)) listenForShakes() else stopShakes()
        startCheckins()
        startSimWatch()
        if (config.optBoolean("relay", true) && config.optJSONObject("api") != null) {
            BleSos.startScan(this) { b, rssi -> onBeaconHeard(b, rssi) }
        } else {
            BleSos.stopScan(this)
        }
        running = true
        instance = this
        emit("trip", mapOf("running" to true))
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        instance = null
        stopShakes()
        simReceiver?.let { runCatching { unregisterReceiver(it) } }
        simReceiver = null
        BleSos.stopScan(this)
        BleSos.stopBeacon(this)
        net.shutdown()
        runCatching { (getSystemService(LOCATION_SERVICE) as LocationManager).removeUpdates(this) }
        handler.removeCallbacksAndMessages(null)
        siren.stop()
        wakeLock?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    // ---- Foreground notification ----

    private fun text(key: String, fallback: String) = config.optJSONObject("texts")?.optString(key)?.takeIf { it.isNotEmpty() } ?: fallback

    private fun startInForeground() {
        val n = NotificationCompat.Builder(this, CHANNEL_TRIP)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(text("runningTitle", "NISAARTHI"))
            .setContentText(text("runningText", "Shake the phone hard 3 times for SOS"))
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(openAppIntent(false))
            .addAction(0, text("endTrip", "End trip"), serviceIntent(ACTION_STOP, 1))
            .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_TRIP, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
        } else {
            startForeground(NOTIF_TRIP, n)
        }
    }

    // ---- Shake ----

    private fun stopShakes() {
        if (!shakeListening) return
        (getSystemService(SENSOR_SERVICE) as SensorManager).unregisterListener(this)
        wakeLock?.let { if (it.isHeld) it.release() }
        shakeListening = false
    }

    private fun listenForShakes() {
        if (shakeListening) return
        shakeListening = true
        val sm = getSystemService(SENSOR_SERVICE) as SensorManager
        // A wake-up accelerometer keeps working with the screen off without holding the CPU awake.
        val wakeUp = sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER, true)
        val sensor = wakeUp ?: sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) ?: return
        // Readings may arrive up to 0.3 s late in a batch, which saves battery and is still fast enough.
        sm.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME, 300_000, handler)
        if (wakeUp == null) {
            // Without a wake-up sensor the CPU must stay awake for readings to arrive; only for the trip.
            val pm = getSystemService(POWER_SERVICE) as PowerManager
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "nisaarthi:shake").apply {
                setReferenceCounted(false)
                acquire(tripMillisLeft().coerceAtLeast(60_000))
            }
        }
    }

    override fun onSensorChanged(e: SensorEvent) {
        // event timestamps are nanoseconds since boot; convert to milliseconds
        detector.onReading(e.values[0], e.values[1], e.values[2], e.timestamp / 1_000_000)
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    private fun onShake() {
        if (sosState != SosState.IDLE) return
        startCountdown()
    }

    // ---- Location (kept fresh during the trip so the SMS has it even with no signal later) ----

    @SuppressLint("MissingPermission")
    private fun listenForLocation() {
        if (!hasPermission(Manifest.permission.ACCESS_FINE_LOCATION) && !hasPermission(Manifest.permission.ACCESS_COARSE_LOCATION)) return
        val lm = getSystemService(LOCATION_SERVICE) as LocationManager
        for (provider in listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)) {
            if (runCatching { lm.isProviderEnabled(provider) }.getOrDefault(false)) {
                lm.requestLocationUpdates(provider, 30_000L, 20f, this, Looper.getMainLooper())
                lm.getLastKnownLocation(provider)?.let { onLocationChanged(it) }
            }
        }
    }

    override fun onLocationChanged(location: Location) {
        val old = lastFix
        // Prefer newer fixes; between fixes of similar age keep the more accurate one
        if (old == null || location.time - old.time > 60_000 || location.accuracy <= old.accuracy) lastFix = location
    }

    @Deprecated("Needed for older Android versions")
    override fun onStatusChanged(provider: String?, status: Int, extras: android.os.Bundle?) {}
    override fun onProviderEnabled(provider: String) {}
    override fun onProviderDisabled(provider: String) {}

    // ---- SOS ----

    private fun startCountdown() {
        sosState = SosState.COUNTDOWN
        secondsLeft = config.optInt("countdown", 5)
        vibrate(longArrayOf(0, 500, 200, 500, 200, 500))
        tick()
    }

    private fun tick() {
        if (sosState != SosState.COUNTDOWN) return
        if (secondsLeft <= 0) { sendSos(); return }
        showSosNotification(text("countdown", "Sending SOS in {n} s").replace("{n}", secondsLeft.toString()),
            listOf(text("cancel", "Cancel") to serviceIntent(ACTION_CANCEL_SOS, 2)))
        emit("sos", mapOf("state" to "countdown", "secondsLeft" to secondsLeft))
        secondsLeft -= 1
        handler.postDelayed({ tick() }, 1000)
    }

    private fun cancelSos() {
        if (sosState != SosState.COUNTDOWN) return
        sosState = SosState.IDLE
        handler.removeCallbacksAndMessages(null)
        scheduleTripEnd()
        startCheckins()
        startSimWatch()
        vibrate(null)
        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).cancel(NOTIF_SOS)
        emit("sos", mapOf("state" to "cancelled"))
    }

    private fun sendSos() {
        sosState = SosState.SENT
        val fix = lastFix
        val body = SosMessage.build(config.optString("message"), config.optString("noLocationMessage", "SOS!"),
            fix?.latitude, fix?.longitude)
        val contacts = config.optJSONArray("contacts")
        var sent = 0
        var failed = 0
        if (contacts != null && hasPermission(Manifest.permission.SEND_SMS)) {
            val sms = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) getSystemService(SmsManager::class.java)
                      else @Suppress("DEPRECATION") SmsManager.getDefault()
            val parts = sms.divideMessage(body)  // Indian scripts fit fewer characters per SMS
            for (i in 0 until contacts.length()) {
                val number = SosMessage.cleanNumber(contacts.getJSONObject(i).optString("phone"))
                if (number.isEmpty()) continue
                runCatching { sms.sendMultipartTextMessage(number, null, parts, null, null) }
                    .onSuccess { sent++ }.onFailure { failed++ }
            }
        } else {
            failed = contacts?.length() ?: 0
        }
        if (config.optBoolean("sirenAuto", true)) siren.start()
        vibrate(null)
        val title = if (sent > 0) text("sent", "SOS sent to {n} contacts").replace("{n}", sent.toString())
                    else text("sentFailed", "SOS SMS could not be sent. Call 112.")
        val actions = mutableListOf(text("call112", "Call 112") to dialIntent())
        if (siren.playing) actions.add(text("stopSiren", "Stop siren") to serviceIntent(ACTION_STOP_SIREN, 3))
        showSosNotification(title, actions)
        emit("sos", mapOf("state" to "sent", "sent" to sent, "failed" to failed,
            "lat" to fix?.latitude, "lon" to fix?.longitude, "siren" to siren.playing))
        sosOnline(fix, sent, 0)
        // For a phone with no SIM and no internet: nearby NISAARTHI phones pick this up and relay it
        if (config.optString("beacon").isNotEmpty()) {
            beaconUntil = System.currentTimeMillis() + BleSos.BEACON_MS
            handler.removeCallbacks(beaconRefresh)
            handler.post(beaconRefresh)
        }
        // Ready for another SOS later; the "sent" notification stays until dismissed
        handler.postDelayed({ if (sosState == SosState.SENT) sosState = SosState.IDLE }, 60_000)
        scheduleTripEnd()
    }

    private fun stopSiren() {
        siren.stop()
        emit("siren", mapOf("playing" to false))
    }

    private fun showSosNotification(title: String, actions: List<Pair<String, PendingIntent>>) {
        val b = NotificationCompat.Builder(this, CHANNEL_SOS)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(title)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOnlyAlertOnce(true)
            .setAutoCancel(false)
            .setContentIntent(openAppIntent(true))
            // Opens the app over the lock screen (needs the "full-screen alerts" permission on Android 14+)
            .setFullScreenIntent(openAppIntent(true), true)
        actions.forEach { (label, pi) -> b.addAction(0, label, pi) }
        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIF_SOS, b.build())
    }

    // ---- Server: check-ins and SOS over the internet ----

    private fun startCheckins() {
        handler.removeCallbacks(checkinLoop)
        if (config.optJSONObject("server") != null && config.optJSONObject("api") != null) handler.post(checkinLoop)
    }

    private fun startSimWatch() {
        handler.removeCallbacks(simWatch)
        if (config.optJSONObject("server") == null || config.optJSONObject("api") == null) return
        if (simReceiver == null) {
            // The system broadcast makes the check instant; polling every 10 s covers phones that don't send it
            simReceiver = object : BroadcastReceiver() {
                override fun onReceive(c: Context?, i: Intent?) { handler.post { checkSim() } }
            }
            val filter = IntentFilter("android.intent.action.SIM_STATE_CHANGED")
            runCatching {
                if (Build.VERSION.SDK_INT >= 33) registerReceiver(simReceiver, filter, Context.RECEIVER_EXPORTED)
                else registerReceiver(simReceiver, filter)
            }
        }
        handler.post(simWatch)
    }

    private fun checkSim() {
        val now = ServerClient.simState(this)
        if (now == "absent" && (lastSim == "ready" || simGoneAt > 0)) {
            if (simGoneAt == 0L) simGoneAt = System.currentTimeMillis()
            if (!simReported && System.currentTimeMillis() - simGoneAt >= SIM_GRACE_MS) {
                simReported = true
                emit("sim", mapOf("state" to "absent"))
                startCheckins()  // check in now with "sim": "absent", then every 30 s
            } else if (!simReported) {
                handler.postDelayed({ checkSim() }, SIM_GRACE_MS + 500)
            }
        } else if (now == "ready") {
            simGoneAt = 0L
        }
        if (now != "absent" || lastSim == null) lastSim = now
    }

    /** The SIM state to tell the server: a removal still inside its 20 s grace is not reported yet. */
    private fun reportedSim(): String? {
        val now = ServerClient.simState(this)
        return if (now == "absent" && lastSim == "ready" && !simReported) null else now
    }

    private fun checkIn() {
        val api = config.optJSONObject("api") ?: return
        val tripId = config.optJSONObject("server")?.optString("tripId")?.takeIf { it.isNotEmpty() } ?: return
        lastFix?.let { fix ->
            if (fix.time != lastQueuedFix) {
                pending.put(ServerClient.point(this, fix, reportedSim()))
                lastQueuedFix = fix.time
            }
        }
        while (pending.length() > 100) pending.remove(0)
        val count = pending.length()
        // An empty list still tells the server the phone is alive
        val body = JSONObject().put("points", JSONArray(pending.toString())).put("background", true)
            .put("sim", reportedSim())  // null leaves the key out
        net.execute {
            val res = ServerClient.post(api.optString("url"), api.optString("token"), "/trips/$tripId/checkins", body)
            handler.post {
                if (config.optJSONObject("server")?.optString("tripId") != tripId) return@post  // a newer trip
                if (res.ok || res.permanent) repeat(count) { if (pending.length() > 0) pending.remove(0) }
                val status = res.json?.optString("status")
                if (res.ok && status == "ended" && sosState == SosState.IDLE) {
                    endTrip(if (res.json?.optBoolean("arrived") == true) "arrived" else "server_ended")
                }
            }
        }
    }

    /** Someone near us sent a Bluetooth SOS: pass it to the server and tell this phone's user. */
    private fun onBeaconHeard(b: BeaconCodec.Beacon, rssi: Int) {
        if (b.code.equals(config.optString("beacon"), ignoreCase = true)) return  // our own
        val api = config.optJSONObject("api") ?: return
        val now = System.currentTimeMillis()
        if (now - (relayedAt[b.code] ?: 0L) < 120_000) return
        relayedAt[b.code] = now
        val body = JSONObject().put("code", b.code).put("rssi", rssi)
        if (b.lat != null && b.lon != null) body.put("lat", b.lat).put("lon", b.lon)
        lastFix?.let { body.put("relay_lat", it.latitude).put("relay_lon", it.longitude) }
        net.execute {
            val res = ServerClient.post(api.optString("url"), api.optString("token"), "/sos/relay", body)
            if (!res.ok) handler.post { relayedAt.remove(b.code) }  // try again next time it is heard
        }
        if (now - (notifiedAt[b.code] ?: 0L) > 30 * 60_000L) {
            notifiedAt[b.code] = now
            val n = NotificationCompat.Builder(this, CHANNEL_SOS)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle(text("relayTitle", "Someone nearby sent an SOS"))
                .setContentText(text("relayText", "A NISAARTHI user near you needs help. Their contacts are being alerted. If it is safe, call 112."))
                .setCategory(NotificationCompat.CATEGORY_ALARM)
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setAutoCancel(true)
                .addAction(0, text("call112", "Call 112"), dialIntent())
                .build()
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIF_RELAY, n)
        }
    }

    /** Sends the SOS to the server, which texts the contacts. Retries every 15 s for 5 minutes. */
    private fun sosOnline(fix: Location?, smsSent: Int, attempt: Int) {
        val api = config.optJSONObject("api") ?: return
        val body = JSONObject()
            .put("trip_id", config.optJSONObject("server")?.optString("tripId"))
            .put("source", "shake")
            .put("sms_sent", smsSent)
            .put("background", true)
            .put("at", Instant.now().toString())
            .put("battery", ServerClient.battery(this))
        if (fix != null) body.put("lat", fix.latitude).put("lon", fix.longitude).put("accuracy", fix.accuracy.toDouble())
        emit("sos", mapOf("internet" to if (attempt == 0) "sending" else "retrying"))
        net.execute {
            val res = ServerClient.post(api.optString("url"), api.optString("token"), "/sos", body)
            handler.post {
                when {
                    res.ok -> emit("sos", mapOf("internet" to "sent",
                        "internetSent" to if (res.json?.optBoolean("deduped") == true) 0 else res.json?.optInt("sent")))
                    !res.permanent && attempt < 20 -> handler.postDelayed({ sosOnline(lastFix ?: fix, smsSent, attempt + 1) }, 15_000)
                    else -> emit("sos", mapOf("internet" to "failed"))
                }
            }
        }
    }

    // ---- Trip end ----

    private fun tripMillisLeft(): Long {
        val endAt = config.optLong("endAt")
        return if (endAt > 0) endAt - System.currentTimeMillis() else DEFAULT_TRIP_MS
    }

    private fun scheduleTripEnd() {
        handler.postDelayed({ if (sosState == SosState.IDLE) endTrip("timeout") else scheduleTripEnd() },
            tripMillisLeft().coerceAtLeast(60_000))
    }

    private fun endTrip(reason: String) {
        prefs(this).edit().remove(KEY_CONFIG).apply()
        emit("trip", mapOf("running" to false, "reason" to reason))
        running = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    // ---- Helpers ----

    private fun hasPermission(p: String) = ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

    private fun vibrate(pattern: LongArray?) {
        val v = getSystemService(VIBRATOR_SERVICE) as? Vibrator ?: return
        if (pattern == null) v.cancel() else v.vibrate(VibrationEffect.createWaveform(pattern, -1))
    }

    private fun serviceIntent(action: String, code: Int): PendingIntent =
        PendingIntent.getService(this, code, Intent(this, ShakeService::class.java).setAction(action),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    private fun openAppIntent(sos: Boolean): PendingIntent =
        PendingIntent.getActivity(this, if (sos) 10 else 11,
            Intent(this, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(MainActivity.EXTRA_SOS, sos),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    private fun dialIntent(): PendingIntent =
        PendingIntent.getActivity(this, 12, Intent(Intent.ACTION_DIAL, Uri.parse("tel:112"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)

    private fun emit(event: String, data: Map<String, Any?>) {
        handler.post { listener?.invoke(event, data) }
    }

    companion object {
        const val ACTION_START = "in.nisaarthi.app.START"
        const val ACTION_STOP = "in.nisaarthi.app.STOP"
        const val ACTION_CANCEL_SOS = "in.nisaarthi.app.CANCEL_SOS"
        const val ACTION_STOP_SIREN = "in.nisaarthi.app.STOP_SIREN"
        const val EXTRA_CONFIG = "config"
        private const val KEY_CONFIG = "trip_config"
        private const val CHANNEL_TRIP = "trip"
        private const val CHANNEL_SOS = "sos"
        private const val NOTIF_TRIP = 1
        private const val NOTIF_SOS = 2
        private const val NOTIF_RELAY = 3
        private const val DEFAULT_TRIP_MS = 6 * 3600 * 1000L  // no deadline given: stop after 6 hours
        private const val SIM_POLL_MS = 10_000L
        private const val SIM_GRACE_MS = 20_000L   // a SIM that comes back within 20 s (loose tray) is not reported
        private const val SIM_CHECKIN_MS = 30_000L

        @Volatile var running = false
            private set
        @Volatile var sosState = SosState.IDLE
            private set
        @Volatile var instance: ShakeService? = null
            private set
        /** Set by the plugin to pass events to the app. */
        var listener: ((String, Map<String, Any?>) -> Unit)? = null

        fun secondsLeft() = instance?.secondsLeft ?: 0
        fun sirenPlaying() = instance?.siren?.playing ?: false

        fun prefs(c: Context) = c.getSharedPreferences("nisaarthi_shake", Context.MODE_PRIVATE)

        fun createChannels(c: Context) {
            val nm = c.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(NotificationChannel(CHANNEL_TRIP, "Trip protection", NotificationManager.IMPORTANCE_LOW)
                .apply { description = "Shown while shake-for-SOS is on during a trip" })
            nm.createNotificationChannel(NotificationChannel(CHANNEL_SOS, "SOS", NotificationManager.IMPORTANCE_HIGH)
                .apply {
                    description = "SOS countdown and confirmation"
                    lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                    enableVibration(true)
                })
        }
    }
}
