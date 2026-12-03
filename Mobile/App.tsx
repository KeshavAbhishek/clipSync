import React, { useEffect, useState } from "react";
import { ActivityIndicator, StyleSheet, View } from "react-native";
import AsyncStorage from "@react-native-async-storage/async-storage";
import { StatusBar } from "expo-status-bar";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { stopBackgroundSync } from "./src/services/backgroundSync";
import PairingScreen from "./src/screens/PairingScreen";
import ClipboardSyncScreen from "./src/screens/ClipboardSyncScreen";
import { PairingConfig } from "./src/types/clipboard";

const STORAGE_KEY = "clipsync_pairing_v1";

export default function App() {
  const [loading, setLoading] = useState(true);
  const [config, setConfig] = useState<PairingConfig | null>(null);

  useEffect(() => {
    AsyncStorage.getItem(STORAGE_KEY)
      .then((raw) => {
        if (raw) {
          setConfig(JSON.parse(raw));
        }
      })
      .finally(() => setLoading(false));
  }, []);

  const handlePaired = async (cfg: PairingConfig) => {
    await AsyncStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
    setConfig(cfg);
  };

  const handleUnpair = async () => {
    await stopBackgroundSync();
    await AsyncStorage.removeItem(STORAGE_KEY);
    setConfig(null);
  };

  if (loading) {
    return (
      <SafeAreaProvider>
        <View style={styles.center}>
          <ActivityIndicator size="large" color="#3b82f6" />
          <StatusBar style="light" />
        </View>
      </SafeAreaProvider>
    );
  }

  return (
    <SafeAreaProvider>
      <StatusBar style="light" />
      {config ? (
        <ClipboardSyncScreen config={config} onUnpair={handleUnpair} />
      ) : (
        <PairingScreen onPaired={handlePaired} />
      )}
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  center: { flex: 1, backgroundColor: "#0b1120", justifyContent: "center", alignItems: "center" },
});
