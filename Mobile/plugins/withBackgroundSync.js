const fs = require("fs");
const path = require("path");
const {
  withAndroidManifest,
  withDangerousMod,
  withMainApplication,
} = require("@expo/config-plugins");

const FILE_PATHS_XML = `<?xml version="1.0" encoding="utf-8"?>
<paths xmlns:android="http://schemas.android.com/apk/res/android">
    <cache-path name="clipsync_cache" path="." />
</paths>
`;

function buildForegroundServiceKt(pkg) {
  return `package ${pkg}

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.content.FileProvider
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class ClipSyncForegroundService : Service() {

    companion object {
        const val PREFS_NAME = "clipsync_bg_prefs"
        const val KEY_ENABLED = "enabled"
        const val KEY_BASE_URL = "base_url"
        const val KEY_TOKEN = "token"
        const val KEY_PC_NAME = "pc_name"
        const val KEY_DEVICE_LABEL = "device_label"

        const val ACTION_START = "com.clipsync.mobile.ACTION_START_BG"
        const val ACTION_STOP = "com.clipsync.mobile.ACTION_STOP_BG"

        private const val CHANNEL_ID = "clipsync_bg_channel"
        private const val NOTIFICATION_ID = 8765

        @Volatile
        var isRunning: Boolean = false
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val client: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .pingInterval(25, TimeUnit.SECONDS)
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build()
    }

    private var webSocket: WebSocket? = null
    private var shouldRun = false
    private var connectionAttempt = 0
    private var baseUrl = ""
    private var token = ""
    private var pcName = "PC"
    private var deviceLabel = "Android"

    private var lastCopiedId = ""
    private var lastCopiedHash = ""
    private val reconnectRunnable = Runnable { connectWebSocket() }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(KEY_ENABLED, false)
                .apply()
            stopSelfCleanly()
            return START_NOT_STICKY
        }

        val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        if (intent != null && intent.hasExtra(KEY_BASE_URL)) {
            baseUrl = intent.getStringExtra(KEY_BASE_URL) ?: ""
            token = intent.getStringExtra(KEY_TOKEN) ?: ""
            pcName = intent.getStringExtra(KEY_PC_NAME) ?: "PC"
            deviceLabel = intent.getStringExtra(KEY_DEVICE_LABEL) ?: "Android"
            prefs.edit()
                .putBoolean(KEY_ENABLED, true)
                .putString(KEY_BASE_URL, baseUrl)
                .putString(KEY_TOKEN, token)
                .putString(KEY_PC_NAME, pcName)
                .putString(KEY_DEVICE_LABEL, deviceLabel)
                .apply()
        } else {
            val enabled = prefs.getBoolean(KEY_ENABLED, false)
            if (!enabled) {
                stopSelf()
                return START_NOT_STICKY
            }
            baseUrl = prefs.getString(KEY_BASE_URL, "") ?: ""
            token = prefs.getString(KEY_TOKEN, "") ?: ""
            pcName = prefs.getString(KEY_PC_NAME, "PC") ?: "PC"
            deviceLabel = prefs.getString(KEY_DEVICE_LABEL, "Android") ?: "Android"
        }

        if (baseUrl.isBlank() || token.isBlank()) {
            stopSelf()
            return START_NOT_STICKY
        }

        val notification = buildNotification("Connecting to $pcName...")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }

        isRunning = true
        shouldRun = true
        connectWebSocket()
        return START_STICKY
    }

    override fun onDestroy() {
        stopSelfCleanly()
        super.onDestroy()
    }

    private fun stopSelfCleanly() {
        shouldRun = false
        connectionAttempt++
        isRunning = false
        mainHandler.removeCallbacks(reconnectRunnable)
        try {
            webSocket?.close(1000, "Stopped")
        } catch (_: Exception) {
        }
        webSocket = null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            @Suppress("DEPRECATION")
            stopForeground(true)
        }
        stopSelf()
    }

    private fun connectWebSocket() {
        if (!shouldRun || baseUrl.isBlank() || token.isBlank()) return

        mainHandler.removeCallbacks(reconnectRunnable)
        val attempt = ++connectionAttempt
        webSocket?.cancel()
        webSocket = null
        val pairingToken = token
        Thread {
            val discovered = ClipSyncDiscovery.find(this, pairingToken)
            mainHandler.post {
                if (shouldRun && connectionAttempt == attempt) {
                    if (discovered != null) baseUrl = discovered
                    openWebSocket(attempt)
                }
            }
        }.start()
    }

    private fun reconnect(attempt: Int) {
        mainHandler.post {
            if (shouldRun && connectionAttempt == attempt) {
                updateNotification("Waiting for $pcName on Wi-Fi...")
                mainHandler.removeCallbacks(reconnectRunnable)
                mainHandler.postDelayed(reconnectRunnable, 3000)
            }
        }
    }

    private fun openWebSocket(attempt: Int) {
        val wsBase = baseUrl
            .trimEnd('/')
            .replaceFirst(Regex("^http://", RegexOption.IGNORE_CASE), "ws://")
            .replaceFirst(Regex("^https://", RegexOption.IGNORE_CASE), "wss://")
        val encodedToken = URLEncoder.encode(token, "UTF-8")
        val encodedDevice = URLEncoder.encode(deviceLabel, "UTF-8")
        val wsUrl = "$wsBase/ws?token=$encodedToken&device=$encodedDevice"

        val request = Request.Builder().url(wsUrl).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                updateNotification("Live • Listening for copies from $pcName")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleSocketMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                reconnect(attempt)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                reconnect(attempt)
            }
        })
    }

    private fun handleSocketMessage(raw: String) {
        try {
            val msg = JSONObject(raw)
            when (msg.optString("event")) {
                "init" -> {
                    val items = msg.optJSONArray("items")
                    if (items != null && items.length() > 0) {
                        val latest = items.optJSONObject(0)
                        if (latest != null) {
                            processIncomingItem(latest)
                        }
                    }
                }
                "new_item" -> {
                    val item = msg.optJSONObject("item")
                    if (item != null) {
                        processIncomingItem(item)
                    }
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun processIncomingItem(item: JSONObject) {
        val id = item.optString("id")
        val type = item.optString("type")
        val content = item.optString("content")
        val sha256 = item.optString("sha256")
        val sourceDevice = item.optString("source_device")
        val fileUrl = item.optString("file_url")

        if (id.isBlank()) return
        if (sourceDevice == deviceLabel || sourceDevice.startsWith(deviceLabel)) return
        if (id == lastCopiedId || (sha256.isNotBlank() && sha256 == lastCopiedHash)) return

        lastCopiedId = id
        if (sha256.isNotBlank()) {
            lastCopiedHash = sha256
        }

        if (type == "text" && content.isNotEmpty()) {
            mainHandler.post {
                try {
                    val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("ClipSync", content))
                    updateNotification("Copied text from $sourceDevice")
                } catch (_: Exception) {
                }
            }
        } else if (type == "image" && fileUrl.isNotBlank()) {
            downloadAndCopyImage(id, fileUrl, sourceDevice)
        }
    }

    private fun downloadAndCopyImage(id: String, fileUrl: String, sourceDevice: String) {
        try {
            val cleanBase = baseUrl.trimEnd('/')
            val encodedToken = URLEncoder.encode(token, "UTF-8")
            val fullUrl = "$cleanBase$fileUrl?token=$encodedToken"
            val req = Request.Builder().url(fullUrl).build()
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return
                val bytes = resp.body?.bytes() ?: return
                val outFile = File(cacheDir, "clipsync_bg_\${id}.png")
                outFile.writeBytes(bytes)
                val uri = FileProvider.getUriForFile(
                    this,
                    "\${packageName}.clipsync.fileprovider",
                    outFile
                )
                mainHandler.post {
                    try {
                        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newUri(contentResolver, "ClipSync Image", uri))
                        updateNotification("Copied image from $sourceDevice")
                    } catch (_: Exception) {
                    }
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val channel = NotificationChannel(
                CHANNEL_ID,
                "ClipSync Background Sync",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps ClipSync connected to your laptop clipboard in the background"
                setShowBadge(false)
            }
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(statusText: String): Notification {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)
        val contentPendingIntent = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val stopIntent = Intent(this, ClipSyncForegroundService::class.java).apply {
            action = ACTION_STOP
        }
        val stopPendingIntent = PendingIntent.getService(
            this,
            1,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("ClipSync Active")
            .setContentText(statusText)
            .setSmallIcon(applicationInfo.icon)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(contentPendingIntent)
            .addAction(0, "Stop", stopPendingIntent)
            .build()
    }

    private fun updateNotification(statusText: String) {
        try {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.notify(NOTIFICATION_ID, buildNotification(statusText))
        } catch (_: Exception) {
        }
    }
}
`;
}

function buildModuleKt(pkg) {
  return `package ${pkg}

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import androidx.core.content.ContextCompat
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import java.io.File

class ClipSyncBackgroundModule(
    reactContext: ReactApplicationContext
) : ReactContextBaseJavaModule(reactContext) {

    override fun getName(): String = "ClipSyncBackground"

    @ReactMethod
    fun hasDownloadFolder(folder: String, promise: Promise) {
        val tree = Uri.parse(folder)
        val resolver = reactApplicationContext.contentResolver
        val available = try {
            resolver.persistedUriPermissions.any { it.uri == tree && it.isWritePermission } &&
                resolver.query(
                    DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree)),
                    arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID), null, null, null
                )?.use { it.moveToFirst() } == true
        } catch (_: Exception) {
            false
        }
        promise.resolve(available)
    }

    @ReactMethod
    fun saveDownload(folder: String, source: String, name: String, mime: String, promise: Promise) {
        Thread {
            val resolver = reactApplicationContext.contentResolver
            var created: Uri? = null
            try {
                val cache = reactApplicationContext.cacheDir.canonicalFile
                val file = File(requireNotNull(Uri.parse(source).path)).canonicalFile
                require(file.parentFile == cache)
                val tree = Uri.parse(folder)
                val parent = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
                val document = DocumentsContract.createDocument(resolver, parent, mime, name)
                    ?: error("Could not create the download")
                created = document
                file.inputStream().use { input ->
                    val output = resolver.openOutputStream(document, "w") ?: error("Cannot write to folder")
                    output.use { input.copyTo(it) }
                }
                promise.resolve(document.toString())
            } catch (e: Exception) {
                created?.let { runCatching { DocumentsContract.deleteDocument(resolver, it) } }
                promise.reject("SAVE_DOWNLOAD", e.message, e)
            }
        }.start()
    }

    @ReactMethod
    fun openDownload(uri: String, mime: String, promise: Promise) {
        try {
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(Uri.parse(uri), mime)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            reactApplicationContext.startActivity(intent)
            promise.resolve(true)
        } catch (e: Exception) {
            promise.reject("OPEN_DOWNLOAD", e.message, e)
        }
    }

    @ReactMethod
    fun discover(token: String, promise: Promise) {
        Thread {
            promise.resolve(ClipSyncDiscovery.find(reactApplicationContext, token))
        }.start()
    }

    @ReactMethod
    fun nearbyPcs(promise: Promise) {
        Thread {
            val urls = Arguments.createArray()
            for (url in ClipSyncDiscovery.nearby(reactApplicationContext)) {
                urls.pushString(url)
            }
            promise.resolve(urls)
        }.start()
    }

    @ReactMethod
    fun startService(
        baseUrl: String,
        token: String,
        pcName: String,
        deviceLabel: String,
        promise: Promise
    ) {
        try {
            val ctx = reactApplicationContext
            val intent = Intent(ctx, ClipSyncForegroundService::class.java).apply {
                action = ClipSyncForegroundService.ACTION_START
                putExtra(ClipSyncForegroundService.KEY_BASE_URL, baseUrl)
                putExtra(ClipSyncForegroundService.KEY_TOKEN, token)
                putExtra(ClipSyncForegroundService.KEY_PC_NAME, pcName)
                putExtra(ClipSyncForegroundService.KEY_DEVICE_LABEL, deviceLabel)
            }
            ContextCompat.startForegroundService(ctx, intent)
            promise.resolve(true)
        } catch (e: Exception) {
            promise.reject("START_ERROR", e.message, e)
        }
    }

    @ReactMethod
    fun stopService(promise: Promise) {
        try {
            val ctx = reactApplicationContext
            ctx.getSharedPreferences(ClipSyncForegroundService.PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putBoolean(ClipSyncForegroundService.KEY_ENABLED, false)
                .apply()
            val intent = Intent(ctx, ClipSyncForegroundService::class.java).apply {
                action = ClipSyncForegroundService.ACTION_STOP
            }
            ctx.stopService(intent)
            promise.resolve(true)
        } catch (e: Exception) {
            promise.reject("STOP_ERROR", e.message, e)
        }
    }

    @ReactMethod
    fun isRunning(promise: Promise) {
        promise.resolve(ClipSyncForegroundService.isRunning)
    }
}
`;
}

function buildPackageKt(pkg) {
  return `package ${pkg}

import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.uimanager.ViewManager

class ClipSyncBackgroundPackage : ReactPackage {
    override fun createNativeModules(reactContext: ReactApplicationContext): List<NativeModule> =
        listOf(ClipSyncBackgroundModule(reactContext))

    override fun createViewManagers(reactContext: ReactApplicationContext): List<ViewManager<*, *>> =
        emptyList()
}
`;
}

function ensurePermission(manifest, name) {
  manifest["uses-permission"] = manifest["uses-permission"] || [];
  const exists = manifest["uses-permission"].some(
    (p) => p.$ && p.$["android:name"] === name
  );
  if (!exists) {
    manifest["uses-permission"].push({ $: { "android:name": name } });
  }
}

module.exports = function withBackgroundSync(config) {
  config = withAndroidManifest(config, (modConfig) => {
    const manifest = modConfig.modResults.manifest;
    ensurePermission(manifest, "android.permission.FOREGROUND_SERVICE");
    ensurePermission(manifest, "android.permission.FOREGROUND_SERVICE_DATA_SYNC");
    ensurePermission(manifest, "android.permission.POST_NOTIFICATIONS");
    ensurePermission(manifest, "android.permission.WAKE_LOCK");
    ensurePermission(manifest, "android.permission.ACCESS_NETWORK_STATE");

    const app = manifest.application?.[0];
    if (app) {
      app.service = app.service || [];
      const hasService = app.service.some(
        (s) => s.$ && s.$["android:name"] === ".ClipSyncForegroundService"
      );
      if (!hasService) {
        app.service.push({
          $: {
            "android:name": ".ClipSyncForegroundService",
            "android:enabled": "true",
            "android:exported": "false",
            "android:foregroundServiceType": "dataSync",
          },
        });
      }

      app.provider = app.provider || [];
      const authority = "${applicationId}.clipsync.fileprovider";
      const hasProvider = app.provider.some(
        (p) => p.$ && p.$["android:authorities"] === authority
      );
      if (!hasProvider) {
        app.provider.push({
          $: {
            "android:name": "androidx.core.content.FileProvider",
            "android:authorities": authority,
            "android:exported": "false",
            "android:grantUriPermissions": "true",
          },
          "meta-data": [
            {
              $: {
                "android:name": "android.support.FILE_PROVIDER_PATHS",
                "android:resource": "@xml/clipsync_file_paths",
              },
            },
          ],
        });
      }
    }
    return modConfig;
  });

  config = withDangerousMod(config, [
    "android",
    async (modConfig) => {
      const androidRoot = modConfig.modRequest.platformProjectRoot;
      const pkg = modConfig.android?.package || "com.clipsync.mobile";
      const pkgPath = path.join(androidRoot, "app", "src", "main", "java", ...pkg.split("."));
      const xmlDir = path.join(androidRoot, "app", "src", "main", "res", "xml");

      fs.mkdirSync(pkgPath, { recursive: true });
      fs.mkdirSync(xmlDir, { recursive: true });

      fs.writeFileSync(path.join(xmlDir, "clipsync_file_paths.xml"), FILE_PATHS_XML, "utf8");
      const discovery = fs.readFileSync(path.join(__dirname, "ClipSyncDiscovery.kt"), "utf8");
      fs.writeFileSync(
        path.join(pkgPath, "ClipSyncDiscovery.kt"),
        discovery.replace("package com.clipsync.mobile", `package ${pkg}`),
        "utf8"
      );
      fs.writeFileSync(
        path.join(pkgPath, "ClipSyncForegroundService.kt"),
        buildForegroundServiceKt(pkg),
        "utf8"
      );
      fs.writeFileSync(
        path.join(pkgPath, "ClipSyncBackgroundModule.kt"),
        buildModuleKt(pkg),
        "utf8"
      );
      fs.writeFileSync(
        path.join(pkgPath, "ClipSyncBackgroundPackage.kt"),
        buildPackageKt(pkg),
        "utf8"
      );
      return modConfig;
    },
  ]);

  config = withMainApplication(config, (modConfig) => {
    let contents = modConfig.modResults.contents;
    if (!contents.includes("ClipSyncBackgroundPackage")) {
      if (/val\s+packages\s*=\s*PackageList\(this\)\.packages/.test(contents)) {
        contents = contents.replace(
          /val\s+packages\s*=\s*PackageList\(this\)\.packages/,
          "val packages = PackageList(this).packages\n            packages.add(ClipSyncBackgroundPackage())"
        );
      } else if (/PackageList\(this\)\.packages\.apply\s*\{/.test(contents)) {
        contents = contents.replace(
          /PackageList\(this\)\.packages\.apply\s*\{/,
          "PackageList(this).packages.apply {\n              add(ClipSyncBackgroundPackage())"
        );
      } else {
        throw new Error("withBackgroundSync: could not locate PackageList in MainApplication.kt");
      }
      modConfig.modResults.contents = contents;
    }
    return modConfig;
  });

  return config;
};
