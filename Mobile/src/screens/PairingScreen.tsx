import React, { useState } from "react";
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  StatusBar,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import { CameraView, useCameraPermissions } from "expo-camera";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { findNearbyPcs, supportsNearbyPairing } from "../services/backgroundSync";
import { nearbyPair, pairWithPin, parsePairingUrl, verifyHealth } from "../services/syncApi";
import { PairingConfig } from "../types/clipboard";

interface Props {
  onPaired: (cfg: PairingConfig) => void;
}

export default function PairScreen({ onPaired }: Props) {
  const insets = useSafeAreaInsets();
  const topInset = Math.max(insets.top, Platform.OS === "android" ? StatusBar.currentHeight || 24 : 0);
  const [permission, requestPermission] = useCameraPermissions();
  const [scanning, setScanning] = useState(false);
  const [hostInput, setHostInput] = useState("http://192.168.1.100:8765");
  const [pinInput, setPinInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [nearby, setNearby] = useState<{ url: string; name: string }[]>([]);
  const [approval, setApproval] = useState<{ code: string; pcName: string } | null>(null);

  const joinNearby = async (url: string) => {
    setLoading(true);
    setNearby([]);
    try {
      const cfg = await nearbyPair(url, (code, pcName) => setApproval({ code, pcName }));
      await onPaired(cfg);
    } catch (err) {
      Alert.alert("Could not join", err instanceof Error ? err.message : String(err));
    } finally {
      setApproval(null);
      setLoading(false);
    }
  };

  const handleFindNearby = async () => {
    setLoading(true);
    setNearby([]);
    try {
      const urls = await findNearbyPcs();
      const results = await Promise.allSettled(urls.map(async (url) => {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 1800);
        try {
          const health = await verifyHealth(url, controller.signal);
          if (!health.ok) throw new Error("PC unavailable");
          return { url, name: health.device_name || "ClipSync PC" };
        } finally {
          clearTimeout(timeout);
        }
      }));
      const pcs = results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
      if (pcs.length === 1) {
        await joinNearby(pcs[0].url);
      } else if (pcs.length > 1) {
        setNearby(pcs);
      } else {
        Alert.alert("No nearby PC found", "Open the updated ClipSync on your PC and connect both devices to the same Wi-Fi.");
      }
    } catch {
      Alert.alert("Could not find nearby PCs", "Check Wi-Fi and try again.");
    } finally {
      setLoading(false);
    }
  };

  const handleOpenScanner = async () => {
    if (!permission?.granted) {
      const res = await requestPermission();
      if (!res.granted) {
        Alert.alert("Camera Permission", "Camera access is needed to scan the PC QR code.");
        return;
      }
    }
    setScanning(true);
  };

  const handleBarcodeScanned = async ({ data }: { data: string }) => {
    if (loading) return;
    const parsed = parsePairingUrl(data);
    if (!parsed) {
      Alert.alert("Invalid QR", "This QR code is not a ClipSync pairing code.");
      setScanning(false);
      return;
    }
    setScanning(false);
    setLoading(true);
    try {
      const health = await verifyHealth(parsed.baseUrl);
      onPaired({
        baseUrl: parsed.baseUrl,
        token: parsed.token,
        pcName: health.device_name || "Windows PC",
      });
    } catch (err) {
      Alert.alert(
        "Cannot Reach PC",
        `Ensure phone and PC are on the same Wi-Fi and port 8765 is open.\n${String(err)}`
      );
    } finally {
      setLoading(false);
    }
  };

  const handleManualPair = async () => {
    const normalized = hostInput.trim().startsWith("http")
      ? hostInput.trim()
      : `http://${hostInput.trim()}`;
    if (!pinInput.trim()) {
      Alert.alert("PIN Required", "Enter the 6-digit PIN shown on your PC.");
      return;
    }
    setLoading(true);
    try {
      const cfg = await pairWithPin(normalized, pinInput);
      onPaired(cfg);
    } catch (err) {
      Alert.alert("Pairing Failed", err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  if (scanning) {
    return (
      <View style={styles.scannerContainer}>
        <CameraView
          style={StyleSheet.absoluteFillObject}
          barcodeScannerSettings={{ barcodeTypes: ["qr"] }}
          onBarcodeScanned={handleBarcodeScanned}
        />
        <View style={[styles.scannerOverlay, { bottom: Math.max(insets.bottom, 24) + 20 }]}>
          <Text style={styles.scannerHint}>Point camera at the QR code on your PC</Text>
          <TouchableOpacity style={styles.cancelScanBtn} onPress={() => setScanning(false)}>
            <Text style={styles.btnText}>Cancel</Text>
          </TouchableOpacity>
        </View>
      </View>
    );
  }

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === "ios" ? "padding" : undefined}
    >
      <ScrollView
        contentContainerStyle={[
          styles.scrollContent,
          { paddingTop: topInset + 16, paddingBottom: Math.max(insets.bottom, 16) + 16 },
        ]}
        keyboardShouldPersistTaps="handled"
      >
        <View style={styles.card}>
        <Text style={styles.title}>ClipSync</Text>
        <Text style={styles.subtitle}>
          Sync copied text, screenshots, and files between your phone and PC on the same Wi-Fi.
        </Text>

        {supportsNearbyPairing && (
          <View style={styles.nearby}>
            <TouchableOpacity style={styles.primaryBtn} onPress={handleFindNearby} disabled={loading}>
              <Text style={styles.btnText}>Join nearby PC</Text>
            </TouchableOpacity>
            {nearby.map(({ url, name }) => (
              <TouchableOpacity key={url} style={styles.secondaryBtn} onPress={() => joinNearby(url)}>
                <Text style={styles.btnText}>{name}</Text>
                <Text style={styles.approvalHint}>{url.replace("http://", "")}</Text>
              </TouchableOpacity>
            ))}
            {approval && (
              <View accessibilityLiveRegion="polite">
                <Text style={styles.approvalHint}>
                  On {approval.pcName}, click Approve nearby phone and check that this code matches.
                </Text>
                <Text style={styles.approvalCode}>{approval.code}</Text>
              </View>
            )}
          </View>
        )}

        <TouchableOpacity style={styles.primaryBtn} onPress={handleOpenScanner} disabled={loading}>
          <Text style={styles.btnText}>Scan QR Code on PC</Text>
        </TouchableOpacity>

        <View style={styles.dividerRow}>
          <View style={styles.dividerLine} />
          <Text style={styles.dividerText}>OR PAIR MANUALLY</Text>
          <View style={styles.dividerLine} />
        </View>

        <Text style={styles.label}>PC Address (shown in ClipSync window)</Text>
        <TextInput
          style={styles.input}
          value={hostInput}
          onChangeText={setHostInput}
          placeholder="http://192.168.1.50:8765"
          placeholderTextColor="#64748b"
          autoCapitalize="none"
          autoCorrect={false}
        />

        <Text style={styles.label}>6-Digit PIN</Text>
        <TextInput
          style={styles.input}
          value={pinInput}
          onChangeText={setPinInput}
          placeholder="123456"
          placeholderTextColor="#64748b"
          keyboardType="number-pad"
          maxLength={10}
        />

        <TouchableOpacity
          style={[styles.secondaryBtn, loading && { opacity: 0.6 }]}
          onPress={handleManualPair}
          disabled={loading}
        >
          {loading ? (
            <ActivityIndicator color="#fff" />
          ) : (
            <Text style={styles.btnText}>Connect with PIN</Text>
          )}
        </TouchableOpacity>
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0b1120" },
  scrollContent: { flexGrow: 1, justifyContent: "center", paddingHorizontal: 20 },
  card: {
    backgroundColor: "#111827",
    borderRadius: 20,
    padding: 22,
    borderWidth: 1,
    borderColor: "#1f2937",
  },
  title: { color: "#f8fafc", fontSize: 28, fontWeight: "800", marginBottom: 6 },
  subtitle: { color: "#94a3b8", fontSize: 14, lineHeight: 20, marginBottom: 20 },
  primaryBtn: {
    backgroundColor: "#2563eb",
    paddingVertical: 15,
    borderRadius: 12,
    alignItems: "center",
  },
  secondaryBtn: {
    backgroundColor: "#0d9488",
    paddingVertical: 14,
    borderRadius: 12,
    alignItems: "center",
    marginTop: 14,
  },
  nearby: { marginBottom: 12 },
  approvalHint: { color: "#cbd5e1", textAlign: "center", marginTop: 8 },
  approvalCode: { color: "#f8fafc", textAlign: "center", fontSize: 26, fontWeight: "800", marginTop: 6 },
  btnText: { color: "#ffffff", fontSize: 15, fontWeight: "700" },
  dividerRow: { flexDirection: "row", alignItems: "center", marginVertical: 18 },
  dividerLine: { flex: 1, height: 1, backgroundColor: "#1f2937" },
  dividerText: { color: "#64748b", fontSize: 11, fontWeight: "700", marginHorizontal: 10 },
  label: { color: "#cbd5e1", fontSize: 12, fontWeight: "600", marginBottom: 6, marginTop: 8 },
  input: {
    backgroundColor: "#1e293b",
    color: "#f8fafc",
    borderRadius: 10,
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontSize: 15,
    borderWidth: 1,
    borderColor: "#334155",
  },
  scannerContainer: { flex: 1, backgroundColor: "#000" },
  scannerOverlay: {
    position: "absolute",
    bottom: 50,
    left: 20,
    right: 20,
    alignItems: "center",
    gap: 14,
  },
  scannerHint: {
    color: "#fff",
    backgroundColor: "rgba(0,0,0,0.65)",
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderRadius: 999,
    fontWeight: "600",
  },
  cancelScanBtn: {
    backgroundColor: "#ef4444",
    paddingHorizontal: 28,
    paddingVertical: 12,
    borderRadius: 999,
  },
});
