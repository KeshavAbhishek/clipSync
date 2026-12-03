const { withAndroidManifest } = require("@expo/config-plugins");

/**
 * Enable cleartext HTTP/WebSocket traffic so the Android APK can talk
 * to the Laptop ClipSync server over local Wi-Fi (http://<LAN-IP>:8765).
 */
module.exports = function withCleartextTraffic(config) {
  return withAndroidManifest(config, (modConfig) => {
    const app = modConfig.modResults.manifest.application?.[0];
    if (app && app.$) {
      app.$["android:usesCleartextTraffic"] = "true";
    }
    return modConfig;
  });
};
