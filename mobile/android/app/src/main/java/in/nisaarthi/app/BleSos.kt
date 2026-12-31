package `in`.nisaarthi.app

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.core.content.ContextCompat

/**
 * Bluetooth SOS, for a phone with no SIM and no internet.
 *  - Beacon: after an SOS the phone broadcasts its beacon code and last location (BeaconCodec) for
 *    30 minutes. Range is roughly 30-50 m.
 *  - Scanner: during a trip, other NISAARTHI phones listen for beacons and pass them to the server
 *    (POST /sos/relay), which texts that person's contacts.
 * Every call is safe without Bluetooth, without permission or with Bluetooth off: it just does nothing.
 */
object BleSos {
    private const val TAG = "NisaarthiBle"
    const val BEACON_MS = 30 * 60 * 1000L

    private val main = Handler(Looper.getMainLooper())
    private var advertising: AdvertiseCallback? = null
    private var scanning: ScanCallback? = null
    private var beaconPayload: ByteArray? = null
    private val stopBeaconLater = Runnable { stopBeacon(appContext ?: return@Runnable) }
    private var appContext: Context? = null

    val beaconOn get() = advertising != null
    val scanOn get() = scanning != null

    private fun granted(c: Context, p: String) = ContextCompat.checkSelfPermission(c, p) == PackageManager.PERMISSION_GRANTED

    fun canAdvertise(c: Context) =
        if (Build.VERSION.SDK_INT >= 31) granted(c, Manifest.permission.BLUETOOTH_ADVERTISE) else true

    fun canScan(c: Context) =
        if (Build.VERSION.SDK_INT >= 31) granted(c, Manifest.permission.BLUETOOTH_SCAN)
        else granted(c, Manifest.permission.ACCESS_FINE_LOCATION)

    private fun adapter(c: Context) =
        (c.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter?.takeIf { it.isEnabled }

    /** Broadcast the SOS beacon (again, with a newer location). Returns true if it is on. */
    @SuppressLint("MissingPermission")
    fun startBeacon(c: Context, code: String, lat: Double?, lon: Double?): Boolean {
        appContext = c.applicationContext
        if (!canAdvertise(c)) return false
        val adv = adapter(c)?.bluetoothLeAdvertiser ?: return false
        val payload = runCatching { BeaconCodec.encode(code, lat, lon) }.getOrNull() ?: return false
        if (advertising != null && payload.contentEquals(beaconPayload)) return true
        advertising?.let { runCatching { adv.stopAdvertising(it) } }
        val settings = AdvertiseSettings.Builder()
            .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
            .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
            .setConnectable(false)
            .setTimeout(0)
            .build()
        val data = AdvertiseData.Builder()
            .setIncludeDeviceName(false)
            .setIncludeTxPowerLevel(false)
            .addManufacturerData(BeaconCodec.COMPANY_ID, payload)
            .build()
        val cb = object : AdvertiseCallback() {
            override fun onStartFailure(errorCode: Int) {
                Log.w(TAG, "beacon failed: $errorCode")
                if (advertising === this) advertising = null
            }
        }
        return runCatching { adv.startAdvertising(settings, data, cb) }
            .onSuccess {
                advertising = cb
                beaconPayload = payload
                main.removeCallbacks(stopBeaconLater)
                main.postDelayed(stopBeaconLater, BEACON_MS)
            }.isSuccess
    }

    @SuppressLint("MissingPermission")
    fun stopBeacon(c: Context) {
        main.removeCallbacks(stopBeaconLater)
        val cb = advertising ?: return
        advertising = null
        beaconPayload = null
        runCatching { adapter(c)?.bluetoothLeAdvertiser?.stopAdvertising(cb) }
    }

    /** Listen for other people's SOS beacons. onBeacon runs on the main thread. */
    @SuppressLint("MissingPermission")
    fun startScan(c: Context, onBeacon: (BeaconCodec.Beacon, Int) -> Unit): Boolean {
        if (scanning != null) return true
        if (!canScan(c)) return false
        val scanner = adapter(c)?.bluetoothLeScanner ?: return false
        val filter = ScanFilter.Builder()
            .setManufacturerData(BeaconCodec.COMPANY_ID, BeaconCodec.PREFIX, byteArrayOf(-1, -1))
            .build()
        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_POWER)  // battery matters on a night shift
            .build()
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val beacon = BeaconCodec.decode(result.scanRecord?.getManufacturerSpecificData(BeaconCodec.COMPANY_ID)) ?: return
                main.post { onBeacon(beacon, result.rssi) }
            }
            override fun onScanFailed(errorCode: Int) {
                Log.w(TAG, "scan failed: $errorCode")
                if (scanning === this) scanning = null
            }
        }
        return runCatching { scanner.startScan(listOf(filter), settings, cb) }.onSuccess { scanning = cb }.isSuccess
    }

    @SuppressLint("MissingPermission")
    fun stopScan(c: Context) {
        val cb = scanning ?: return
        scanning = null
        runCatching { adapter(c)?.bluetoothLeScanner?.stopScan(cb) }
    }
}
