package com.clipsync.mobile

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.SystemClock
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.security.MessageDigest
import java.util.UUID
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

object ClipSyncDiscovery {
    fun find(context: Context, token: String): String? =
        if (token.isEmpty()) null else scan(context, token).firstOrNull()

    fun nearby(context: Context): List<String> = scan(context, null)

    private fun scan(context: Context, token: String?): List<String> {
        val addresses = linkedSetOf<String>()
        return try {
            val manager = context.getSystemService(ConnectivityManager::class.java)
            val wifi = manager.allNetworks.firstOrNull {
                manager.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
            } ?: return emptyList()
            val links = manager.getLinkProperties(wifi)?.linkAddresses.orEmpty()
            val nonce = UUID.randomUUID().toString().replace("-", "")
            val protocol = if (token == null) "clipsync-join-v1" else "clipsync-v1"
            val probe = "$protocol $nonce".toByteArray()
            val mac = token?.let {
                Mac.getInstance("HmacSHA256").apply { init(SecretKeySpec(it.toByteArray(), "HmacSHA256")) }
            }

            DatagramSocket().use { socket ->
                wifi.bindSocket(socket)
                socket.broadcast = true
                val targets = mutableSetOf(InetAddress.getByName("255.255.255.255"))
                for (link in links) {
                    if (link.address !is Inet4Address || link.prefixLength !in 1..30) continue
                    val address = link.address.address
                    for (bit in link.prefixLength until 32) {
                        val octet = bit / 8
                        address[octet] = (address[octet].toInt() or (128 shr (bit % 8))).toByte()
                    }
                    targets.add(InetAddress.getByAddress(address))
                }
                for (target in targets) {
                    try {
                        socket.send(DatagramPacket(probe, probe.size, target, 8764))
                    } catch (_: java.io.IOException) {
                    }
                }

                val deadline = SystemClock.elapsedRealtime() + 1000
                val buffer = ByteArray(256)
                while (SystemClock.elapsedRealtime() < deadline) {
                    val packet = DatagramPacket(buffer, buffer.size)
                    socket.soTimeout = (deadline - SystemClock.elapsedRealtime()).coerceAtLeast(1).toInt()
                    socket.receive(packet)
                    val fields = String(buffer, 0, packet.length, Charsets.US_ASCII).split(" ")
                    if (fields.size != (if (mac == null) 3 else 4)) continue
                    if (fields[0] != nonce || fields[1] != packet.address.hostAddress || packet.address !is Inet4Address) continue
                    val port = fields[2].toIntOrNull() ?: continue
                    if (port !in 1..65535) continue
                    val url = "http://${fields[1]}:$port"
                    if (mac == null) {
                        addresses.add(url)
                        if (addresses.size >= 10) break
                        continue
                    }
                    val payload = fields.take(3).joinToString(" ").toByteArray()
                    val expected = mac.doFinal(payload).joinToString("") { "%02x".format(it) }
                    if (MessageDigest.isEqual(expected.toByteArray(), fields[3].toByteArray())) {
                        return listOf(url)
                    }
                }
                addresses.toList()
            }
        } catch (_: SocketTimeoutException) {
            addresses.toList()
        } catch (_: Exception) {
            emptyList()
        }
    }
}
