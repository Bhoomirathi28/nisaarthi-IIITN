package `in`.nisaarthi.app

import android.content.Context
import android.location.Location
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.telephony.TelephonyManager
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.time.Instant

/**
 * Small HTTP client for the trip service: check-ins and SOS over the internet.
 * Runs on a background thread (never call it from the main thread). Works on Wi-Fi with no SIM.
 */
object ServerClient {
    private const val TIMEOUT_MS = 10_000

    /** POST json to base + path. Returns the response, or null if the server could not be reached. */
    fun post(base: String, token: String, path: String, body: JSONObject): Result {
        val conn = (URL(base.trimEnd('/') + path).openConnection() as HttpURLConnection)
        return try {
            conn.requestMethod = "POST"
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.outputStream.use { it.write(body.toString().toByteArray()) }
            val code = conn.responseCode
            val text = (if (code < 400) conn.inputStream else conn.errorStream)?.bufferedReader()?.use { it.readText() } ?: ""
            Result(code, runCatching { JSONObject(text) }.getOrNull())
        } catch (e: Exception) {
            Result(0, null)
        } finally {
            conn.disconnect()
        }
    }

    data class Result(val code: Int, val json: JSONObject?) {
        val ok get() = code in 200..299
        /** 4xx other than 401/429 will not succeed if retried (e.g. the trip no longer exists). */
        val permanent get() = code in 400..499 && code != 401 && code != 429
    }

    fun point(c: Context, fix: Location, sim: String?): JSONObject = JSONObject()
        .put("lat", fix.latitude)
        .put("lon", fix.longitude)
        .put("at", Instant.ofEpochMilli(fix.time).toString())
        .put("accuracy", fix.accuracy.toDouble())
        .put("battery", battery(c))
        .put("sim", sim)
        .put("net", network(c))

    fun battery(c: Context): Int? = runCatching {
        (c.getSystemService(Context.BATTERY_SERVICE) as BatteryManager)
            .getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).takeIf { it in 0..100 }
    }.getOrNull()

    /** "ready", "absent" (no SIM, or it was taken out) or "other". Needs no permission. */
    fun simState(c: Context): String = runCatching {
        when ((c.getSystemService(Context.TELEPHONY_SERVICE) as TelephonyManager).simState) {
            TelephonyManager.SIM_STATE_READY -> "ready"
            TelephonyManager.SIM_STATE_ABSENT -> "absent"
            else -> "other"
        }
    }.getOrDefault("other")

    fun network(c: Context): String = runCatching {
        val cm = c.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return "none"
        when {
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "mobile"
            else -> "other"
        }
    }.getOrDefault("other")
}
