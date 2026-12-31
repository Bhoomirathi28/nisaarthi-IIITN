package `in`.nisaarthi.app

/**
 * The Bluetooth SOS beacon: 20 bytes of manufacturer data (company ID 0xFFFF, reserved for testing).
 *
 *   0-1   'N' 'S'             marks a NISAARTHI beacon
 *   2     version (1)
 *   3     flags: bit 0 = has location
 *   4-11  beacon code (8 bytes): the account's code from GET /users/me/beacon. It says nothing about
 *         the person by itself; only the server can match it, and the relayer is never told who it was.
 *   12-15 latitude  x 1e6, signed, big-endian
 *   16-19 longitude x 1e6, signed, big-endian
 *
 * With the flags Android adds, the whole advert is 27 of the 31 bytes allowed.
 */
object BeaconCodec {
    const val COMPANY_ID = 0xFFFF
    const val SIZE = 20
    private const val VERSION: Byte = 1
    val PREFIX = byteArrayOf('N'.code.toByte(), 'S'.code.toByte())

    data class Beacon(val code: String, val lat: Double?, val lon: Double?)

    fun encode(code: String, lat: Double?, lon: Double?): ByteArray {
        require(code.length == 16 && code.all { it in "0123456789abcdefABCDEF" }) { "code must be 16 hex characters" }
        val out = ByteArray(SIZE)
        out[0] = PREFIX[0]; out[1] = PREFIX[1]; out[2] = VERSION
        val hasLoc = lat != null && lon != null
        out[3] = if (hasLoc) 1 else 0
        for (i in 0 until 8) out[4 + i] = code.substring(i * 2, i * 2 + 2).toInt(16).toByte()
        if (hasLoc) {
            putInt(out, 12, Math.round(lat!! * 1e6).toInt())
            putInt(out, 16, Math.round(lon!! * 1e6).toInt())
        }
        return out
    }

    /** null if the bytes are not a NISAARTHI beacon of a version this app understands. */
    fun decode(data: ByteArray?): Beacon? {
        if (data == null || data.size < SIZE || data[0] != PREFIX[0] || data[1] != PREFIX[1] || data[2] != VERSION) return null
        val code = (4 until 12).joinToString("") { String.format("%02x", data[it].toInt() and 0xFF) }
        if (data[3].toInt() and 1 == 0) return Beacon(code, null, null)
        val lat = getInt(data, 12) / 1e6
        val lon = getInt(data, 16) / 1e6
        if (lat !in -90.0..90.0 || lon !in -180.0..180.0) return Beacon(code, null, null)
        return Beacon(code, lat, lon)
    }

    private fun putInt(b: ByteArray, at: Int, v: Int) {
        b[at] = (v ushr 24).toByte(); b[at + 1] = (v ushr 16).toByte(); b[at + 2] = (v ushr 8).toByte(); b[at + 3] = v.toByte()
    }

    private fun getInt(b: ByteArray, at: Int): Int =
        ((b[at].toInt() and 0xFF) shl 24) or ((b[at + 1].toInt() and 0xFF) shl 16) or
            ((b[at + 2].toInt() and 0xFF) shl 8) or (b[at + 3].toInt() and 0xFF)
}
