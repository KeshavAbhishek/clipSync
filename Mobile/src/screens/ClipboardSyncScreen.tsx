import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  AppState,
  FlatList,
  Image,
  Platform,
  StatusBar,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import * as Clipboard from "expo-clipboard";
import * as DocumentPicker from "expo-document-picker";
import * as FileSystem from "expo-file-system";
import * as ImagePicker from "expo-image-picker";
import * as Sharing from "expo-sharing";

import {
  buildWebSocketUrl,
  clearAllItems,
  deleteItem,
  DEVICE_LABEL,
  pushText,
  uploadFileUri,
} from "../services/syncApi";
import {
  isBackgroundSyncSupported,
  discoverPairedPc,
  startBackgroundSync,
  stopBackgroundSync,
} from "../services/backgroundSync";
import {
  openSavedDownload,
  saveToDownloadFolder,
  selectDownloadFolder,
  supportsDownloadFolder,
} from "../services/downloadFolder";
import { ClipboardItem, PairingConfig } from "../types/clipboard";

interface Props {
  config: PairingConfig;
  onUnpair: () => void;
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

function stripBase64Prefix(data: string): string {
  return data.replace(/^data:image\/\w+;base64,/i, "");
}

function imageSignature(rawBase64: string): string {
  return `${rawBase64.length}:${rawBase64.slice(0, 48)}:${rawBase64.slice(-48)}`;
}

export default function SyncScreen({ config: pairing, onUnpair }: Props) {
  const [baseUrl, setBaseUrl] = useState(pairing.baseUrl);
  const config = useMemo(() => ({ ...pairing, baseUrl }), [pairing, baseUrl]);
  const insets = useSafeAreaInsets();
  const topInset = Math.max(insets.top, Platform.OS === "android" ? StatusBar.currentHeight || 24 : 0);
  const bottomInset = Math.max(insets.bottom, 16);

  const [items, setItems] = useState<ClipboardItem[]>([]);
  const [connected, setConnected] = useState(false);
  const [paused, setPaused] = useState(false);
  const [draft, setDraft] = useState("");
  const [showSettings, setShowSettings] = useState(false);
  const [autoSendOnOpen, setAutoSendOnOpen] = useState(true);
  const [autoCopyFromPc, setAutoCopyFromPc] = useState(true);
  const [bgSyncEnabled, setBgSyncEnabled] = useState(isBackgroundSyncSupported());
  const [downloads, setDownloads] = useState<
    Record<
      string,
      { active: boolean; done: boolean; progress: number; written: number; total: number; localUri?: string }
    >
  >({});
  const [toast, setToast] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const activeDownloads = useRef(new Set<string>());
  const lastPhoneClipRef = useRef<string>("");
  const lastPhoneImageSigRef = useRef<string>("");
  const lastAutoCopiedIdRef = useRef<string>("");
  const suppressPhoneUploadUntilRef = useRef<number>(0);
  const autoCopyRef = useRef<boolean>(true);
  const autoSendRef = useRef<boolean>(true);
  const bgSyncRef = useRef<boolean>(isBackgroundSyncSupported());
  const isSyncingPhoneRef = useRef<boolean>(false);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const unmountedRef = useRef(false);
  const pendingConnectionRef = useRef<AbortController | null>(null);

  useEffect(() => {
    autoCopyRef.current = autoCopyFromPc;
  }, [autoCopyFromPc]);

  useEffect(() => {
    autoSendRef.current = autoSendOnOpen;
  }, [autoSendOnOpen]);

  useEffect(() => {
    bgSyncRef.current = bgSyncEnabled;
    if (!isBackgroundSyncSupported()) return;
    if (bgSyncEnabled) {
      void startBackgroundSync(pairing, DEVICE_LABEL).catch(() => setBgSyncEnabled(false));
    } else {
      void stopBackgroundSync();
    }
  }, [bgSyncEnabled, pairing]);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 2200);
  }, []);

  const copyIncomingToPhoneClipboard = useCallback(
    async (item: ClipboardItem) => {
      if (!autoCopyRef.current) return;
      if (item.source_device === DEVICE_LABEL) return;
      if (lastAutoCopiedIdRef.current === item.id) return;

      lastAutoCopiedIdRef.current = item.id;
      suppressPhoneUploadUntilRef.current = Date.now() + 3000;

      // Record incoming text so returning to foreground doesn't echo PC -> Phone -> PC
      if (item.type === "text" && item.content) {
        lastPhoneClipRef.current = item.content;
      }

      // When the native Android Foreground Service is active, it already writes incoming items to ClipboardManager
      if (bgSyncRef.current && isBackgroundSyncSupported()) {
        if (item.type === "text") {
          showToast("Synced from PC to phone clipboard");
        } else if (item.type === "image") {
          showToast("PC image synced to phone clipboard");
        }
        return;
      }

      try {
        if (item.type === "text" && item.content) {
          lastPhoneClipRef.current = item.content;
          await Clipboard.setStringAsync(item.content);
          showToast("Copied from PC to phone clipboard");
        } else if (item.type === "image" && item.file_url) {
          const remote = `${config.baseUrl}${item.file_url}?token=${encodeURIComponent(config.token)}`;
          const localUri = `${FileSystem.cacheDirectory}auto_${item.id}.png`;
          const dl = await FileSystem.downloadAsync(remote, localUri);
          const base64 = await FileSystem.readAsStringAsync(dl.uri, {
            encoding: FileSystem.EncodingType.Base64,
          });
          lastPhoneImageSigRef.current = imageSignature(base64);
          await Clipboard.setImageAsync(base64);
          showToast("PC image copied to phone clipboard");
        }
      } catch {
        // Ignore clipboard write errors when OS restricts background/permission
      }
    },
    [config.baseUrl, config.token, showToast]
  );

  const syncPhoneClipboardToPc = useCallback(
    async (notifyIfEmpty: boolean) => {
      if (isSyncingPhoneRef.current) return;
      isSyncingPhoneRef.current = true;
      try {
        const hasImage = await Clipboard.hasImageAsync();
        if (hasImage) {
          const img = await Clipboard.getImageAsync({ format: "png" });
          if (img?.data) {
            const rawBase64 = stripBase64Prefix(img.data);
            const sig = imageSignature(rawBase64);
            if (sig !== lastPhoneImageSigRef.current || notifyIfEmpty) {
              lastPhoneImageSigRef.current = sig;
              const uri = `${FileSystem.cacheDirectory}clip_${Date.now()}.png`;
              await FileSystem.writeAsStringAsync(uri, rawBase64, {
                encoding: FileSystem.EncodingType.Base64,
              });
              await uploadFileUri(config, uri, `phone_clip_${Date.now()}.png`, "image/png");
              showToast("Phone image copied to PC clipboard");
              return;
            }
          }
        }

        let clipText = await Clipboard.getStringAsync();
        if (!clipText && Platform.OS === "ios") {
          try {
            clipText = (await Clipboard.getUrlAsync()) || "";
          } catch {
            clipText = "";
          }
        }

        if (clipText && clipText.trim()) {
          if (clipText !== lastPhoneClipRef.current || notifyIfEmpty) {
            lastPhoneClipRef.current = clipText;
            await pushText(config, clipText);
            showToast("Phone clipboard copied to PC");
          }
          return;
        }

        if (notifyIfEmpty) {
          showToast("Phone clipboard is empty");
        }
      } catch {
        if (notifyIfEmpty) {
          Alert.alert("Sync Failed", "Could not read or send phone clipboard.");
        }
      } finally {
        isSyncingPhoneRef.current = false;
      }
    },
    [config, showToast]
  );

  const connect = useCallback(async () => {
    if (unmountedRef.current || pendingConnectionRef.current || wsRef.current) return;
    const attempt = new AbortController();
    pendingConnectionRef.current = attempt;
    const discovered = await discoverPairedPc(config.token).catch(() => null);
    if (attempt.signal.aborted) return;
    pendingConnectionRef.current = null;
    if (discovered && discovered !== config.baseUrl) {
      setBaseUrl(discovered);
      return;
    }
    const url = buildWebSocketUrl(config);
    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onopen = () => setConnected(true);

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.event === "init") {
          const list: ClipboardItem[] = msg.items || [];
          setItems(list);
          setPaused(Boolean(msg.paused));
          if (list.length > 0) {
            void copyIncomingToPhoneClipboard(list[0]);
          }
        } else if (msg.event === "new_item" && msg.item) {
          setItems((prev) => [msg.item, ...prev.filter((i) => i.id !== msg.item.id)]);
          void copyIncomingToPhoneClipboard(msg.item);
        } else if (msg.event === "delete_item") {
          setItems((prev) => prev.filter((i) => i.id !== msg.id));
        } else if (msg.event === "clear_history") {
          setItems([]);
        } else if (msg.event === "status") {
          setPaused(Boolean(msg.paused));
        }
      } catch {
        // Ignore malformed frame
      }
    };

    ws.onclose = (ev) => {
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      setConnected(false);
      if (ev.code === 4401 && !isBackgroundSyncSupported()) {
        Alert.alert("Session Expired", "Please scan the new QR code or enter the PIN.");
        onUnpair();
        return;
      }
      if (!unmountedRef.current) {
        reconnectTimerRef.current = setTimeout(connect, 2000);
      }
    };
  }, [config, copyIncomingToPhoneClipboard, onUnpair]);

  useEffect(() => {
    unmountedRef.current = false;
    connect();
    return () => {
      unmountedRef.current = true;
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      pendingConnectionRef.current?.abort();
      pendingConnectionRef.current = null;
      const socket = wsRef.current;
      wsRef.current = null;
      socket?.close();
    };
  }, [connect]);

  // Listen for live clipboard changes while the app is open
  useEffect(() => {
    const sub = Clipboard.addClipboardListener(async () => {
      if (Date.now() < suppressPhoneUploadUntilRef.current) {
        // Silently record the local image signature so AppState doesn't echo PC images back later
        try {
          if (await Clipboard.hasImageAsync()) {
            const img = await Clipboard.getImageAsync({ format: "png" });
            if (img?.data) {
              lastPhoneImageSigRef.current = imageSignature(stripBase64Prefix(img.data));
            }
          }
        } catch {
          // Ignore
        }
        return;
      }
      if (autoSendRef.current) {
        void syncPhoneClipboardToPc(false);
      }
    });
    return () => Clipboard.removeClipboardListener(sub);
  }, [syncPhoneClipboardToPc]);

  // Reconnect & sync clipboard when returning to the app
  useEffect(() => {
    const sub = AppState.addEventListener("change", async (nextState) => {
      if (nextState !== "active") return;
      if (wsRef.current?.readyState !== WebSocket.OPEN) {
        void connect();
        return;
      }

      const hadSessionItem = Boolean(lastAutoCopiedIdRef.current || lastPhoneClipRef.current || lastPhoneImageSigRef.current);
      if (autoSendRef.current && hadSessionItem) {
        await syncPhoneClipboardToPc(false);
      }

      // Refresh latest items from PC in case WS disconnected while backgrounded
      try {
        const res = await fetch(`${config.baseUrl}/api/items`, {
          headers: { Authorization: `Bearer ${config.token}` },
        });
        if (res.ok) {
          const data = await res.json();
          const list: ClipboardItem[] = data.items || [];
          setItems(list);
          if (list.length > 0) {
            await copyIncomingToPhoneClipboard(list[0]);
          }
        }
      } catch {
        // Ignore transient network errors
      }

    });
    return () => sub.remove();
  }, [config.baseUrl, config.token, connect, copyIncomingToPhoneClipboard, syncPhoneClipboardToPc]);

  const handleSendDraft = async () => {
    const text = draft.trim();
    if (!text) return;
    try {
      await pushText(config, text);
      lastPhoneClipRef.current = text;
      setDraft("");
      showToast("Sent to PC clipboard");
    } catch {
      Alert.alert("Send Failed", "Could not reach your PC.");
    }
  };

  const handlePasteAndSend = async () => {
    await syncPhoneClipboardToPc(true);
  };

  const handlePickPhoto = async () => {
    const res = await ImagePicker.launchImageLibraryAsync({
      mediaTypes: ["images"],
      quality: 0.95,
    });
    if (res.canceled || !res.assets?.[0]) return;
    const asset = res.assets[0];
    try {
      showToast("Uploading image...");
      await uploadFileUri(
        config,
        asset.uri,
        asset.fileName || `photo_${Date.now()}.jpg`,
        asset.mimeType || "image/jpeg"
      );
      showToast("Image synced to PC");
    } catch {
      Alert.alert("Upload Failed", "Could not upload image.");
    }
  };

  const handlePickFile = async () => {
    const res = await DocumentPicker.getDocumentAsync({ copyToCacheDirectory: true });
    if (res.canceled || !res.assets?.[0]) return;
    const asset = res.assets[0];
    try {
      showToast("Uploading file...");
      await uploadFileUri(
        config,
        asset.uri,
        asset.name,
        asset.mimeType || "application/octet-stream"
      );
      showToast("File synced to PC");
    } catch {
      Alert.alert("Upload Failed", "Could not upload file.");
    }
  };

  const handleCopyImageToClipboard = async (item: ClipboardItem) => {
    if (!item.file_url) return;
    const remote = `${config.baseUrl}${item.file_url}?token=${encodeURIComponent(config.token)}`;
    const localUri = `${FileSystem.cacheDirectory}clip_${item.id}.png`;
    try {
      showToast("Copying image...");
      const dl = await FileSystem.downloadAsync(remote, localUri);
      const base64 = await FileSystem.readAsStringAsync(dl.uri, {
        encoding: FileSystem.EncodingType.Base64,
      });
      suppressPhoneUploadUntilRef.current = Date.now() + 2500;
      lastPhoneImageSigRef.current = imageSignature(base64);
      lastAutoCopiedIdRef.current = item.id;
      await Clipboard.setImageAsync(base64);
      showToast("Image copied to phone clipboard");
    } catch {
      Alert.alert("Copy Failed", "Could not copy image to clipboard.");
    }
  };

  const handleDownloadFile = async (item: ClipboardItem) => {
    if (!item.file_url || activeDownloads.current.has(item.id)) return;
    const existing = downloads[item.id];
    if (existing?.done && existing.localUri) {
      try {
        if (supportsDownloadFolder) {
          await openSavedDownload(existing.localUri, item.mime_type);
        } else if (await Sharing.isAvailableAsync()) {
          await Sharing.shareAsync(existing.localUri);
        }
      } catch {
        Alert.alert("Could not open file", "You can open the saved file from your file manager.");
      }
      return;
    }

    const remote = `${config.baseUrl}${item.file_url}?token=${encodeURIComponent(config.token)}&download=1`;
    const filename = item.content.split(/[\\/]/).pop()?.trim();
    const safeName = filename && filename !== "." && filename !== ".." ? filename : "download.bin";
    const directory = supportsDownloadFolder ? FileSystem.cacheDirectory : FileSystem.documentDirectory;
    const localUri = `${directory}${item.id.slice(0, 8)}_download`;

    activeDownloads.current.add(item.id);
    setDownloads((prev) => ({
      ...prev,
      [item.id]: { active: true, done: false, progress: 0, written: 0, total: item.size || 0 },
    }));

    try {
      const folder = supportsDownloadFolder ? await selectDownloadFolder() : null;
      if (supportsDownloadFolder && !folder) return;
      if (!directory) throw new Error("Download storage unavailable.");
      const downloadResumable = FileSystem.createDownloadResumable(
        remote,
        folder ? localUri : `${localUri}_${encodeURIComponent(safeName)}`,
        {},
        (dp) => {
          const total = dp.totalBytesExpectedToWrite > 0 ? dp.totalBytesExpectedToWrite : item.size || 0;
          const ratio = total > 0 ? Math.min(1, dp.totalBytesWritten / total) : 0.5;
          setDownloads((prev) => ({
            ...prev,
            [item.id]: {
              active: true,
              done: false,
              progress: ratio,
              written: dp.totalBytesWritten,
              total,
            },
          }));
        }
      );

      const res = await downloadResumable.downloadAsync();
      if (!res?.uri || res.status < 200 || res.status >= 300) throw new Error("Download failed.");
      const savedUri = folder ? await saveToDownloadFolder(folder, res.uri, safeName, item.mime_type) : res.uri;

      setDownloads((prev) => ({
        ...prev,
        [item.id]: {
          active: false,
          done: true,
          progress: 1,
          written: item.size || 0,
          total: item.size || 0,
          localUri: savedUri,
        },
      }));
      showToast(folder ? "Saved to your download folder" : "Download complete");

      if (!folder && await Sharing.isAvailableAsync()) {
        await Sharing.shareAsync(res.uri);
      }
    } catch {
      Alert.alert("Download failed", "Check the PC connection and that the download folder is writable.");
    } finally {
      if (supportsDownloadFolder && directory) {
        await FileSystem.deleteAsync(localUri, { idempotent: true }).catch(() => {});
      }
      activeDownloads.current.delete(item.id);
      setDownloads((prev) => {
        if (prev[item.id]?.done) return prev;
        const next = { ...prev };
        delete next[item.id];
        return next;
      });
    }
  };

  const handleCopyTextManual = async (item: ClipboardItem) => {
    lastPhoneClipRef.current = item.content;
    suppressPhoneUploadUntilRef.current = Date.now() + 2000;
    await Clipboard.setStringAsync(item.content);
    showToast("Copied to phone clipboard");
  };

  const renderItem = ({ item }: { item: ClipboardItem }) => {
    const fileUrl = item.file_url
      ? `${config.baseUrl}${item.file_url}?token=${encodeURIComponent(config.token)}`
      : null;
    const isFromPc = item.source_device !== DEVICE_LABEL;
    const autoSyncedToClipboard = isFromPc && autoCopyFromPc;
    const dlState = downloads[item.id];
    const pct = dlState ? Math.round(dlState.progress * 100) : 0;

    return (
      <View style={styles.itemCard}>
        <View style={styles.itemHeader}>
          <View style={styles.itemMetaRow}>
            <View
              style={[
                styles.badge,
                item.type === "text"
                  ? styles.badgeText
                  : item.type === "image"
                  ? styles.badgeImage
                  : styles.badgeFile,
              ]}
            >
              <Text style={styles.badgeLabel}>{item.type.toUpperCase()}</Text>
            </View>
            <Text style={styles.metaText}>
              {item.source_device} • {formatSize(item.size)} • {formatTime(item.created_at)}
            </Text>
          </View>
          <TouchableOpacity onPress={() => deleteItem(config, item.id)}>
            <Text style={styles.deleteBtn}>✕</Text>
          </TouchableOpacity>
        </View>

        {item.type === "text" && (
          <Text style={styles.itemText} numberOfLines={8}>
            {item.content}
          </Text>
        )}

        {item.type === "image" && fileUrl && (
          <Image source={{ uri: fileUrl }} style={styles.previewImage} resizeMode="contain" />
        )}

        {item.type === "file" && <Text style={styles.fileName}>📄 {item.content}</Text>}

        {dlState && (dlState.active || dlState.done) && (
          <View style={styles.progressBox}>
            <View style={styles.progressTrack}>
              <View style={[styles.progressFill, { width: `${pct}%` }]} />
            </View>
            <Text style={styles.progressLabel}>
              {dlState.done
                ? "100% • Downloaded"
                : `${pct}% • ${formatSize(dlState.written)}${dlState.total > 0 ? ` / ${formatSize(dlState.total)}` : ""}`}
            </Text>
          </View>
        )}

        {item.type === "text" && (
          autoSyncedToClipboard ? (
            <Text style={styles.syncedStatusText}>✓ Copied to phone clipboard</Text>
          ) : (
            <TouchableOpacity style={styles.actionBtn} onPress={() => handleCopyTextManual(item)}>
              <Text style={styles.actionBtnText}>Copy to Phone Clipboard</Text>
            </TouchableOpacity>
          )
        )}

        {item.type === "image" && (
          <View style={styles.row}>
            {autoSyncedToClipboard ? (
              <View style={[styles.syncedBadgeBox, { flex: 1 }]}>
                <Text style={styles.syncedStatusText}>✓ Synced to clipboard</Text>
              </View>
            ) : (
              <TouchableOpacity
                style={[styles.actionBtn, { flex: 1 }]}
                onPress={() => handleCopyImageToClipboard(item)}
              >
                <Text style={styles.actionBtnText}>Copy Image</Text>
              </TouchableOpacity>
            )}
            <TouchableOpacity
              style={[styles.actionBtn, styles.downloadBtn, { flex: 1 }]}
              onPress={() => handleDownloadFile(item)}
              disabled={Boolean(dlState?.active)}
            >
              <Text style={styles.downloadBtnText}>
                {dlState?.active ? `Downloading ${pct}%` : dlState?.done ? "Open ✓" : "Download"}
              </Text>
            </TouchableOpacity>
          </View>
        )}

        {item.type === "file" && (
          <TouchableOpacity
            style={[styles.actionBtn, styles.downloadBtn]}
            onPress={() => handleDownloadFile(item)}
            disabled={Boolean(dlState?.active)}
          >
            <Text style={styles.downloadBtnText}>
              {dlState?.active ? `Downloading ${pct}%` : dlState?.done ? "Open ✓" : "Download File"}
            </Text>
          </TouchableOpacity>
        )}
      </View>
    );
  };

  return (
    <View style={styles.container}>
      <View style={[styles.header, { paddingTop: topInset + 10 }]}>
        <View style={styles.headerBrand}>
          <Text style={styles.headerTitle}>ClipSync</Text>
          <View style={styles.statusRow}>
            <View
              style={[
                styles.statusDot,
                { backgroundColor: connected ? (paused ? "#fbbf24" : "#34d399") : "#fbbf24" },
              ]}
            />
            <Text
              style={[
                styles.statusText,
                { color: connected ? (paused ? "#fbbf24" : "#34d399") : "#fbbf24" },
              ]}
              numberOfLines={1}
              ellipsizeMode="tail"
            >
              {connected
                ? paused
                  ? `Paused • ${config.pcName}`
                  : `Live • ${config.pcName}`
                : "Reconnecting..."}
            </Text>
          </View>
        </View>
        <View style={styles.headerActions}>
          <TouchableOpacity
            style={[styles.smallBtn, showSettings && styles.smallBtnActive]}
            onPress={() => setShowSettings((prev) => !prev)}
          >
            <Text style={styles.smallBtnText}>Options</Text>
          </TouchableOpacity>
          <TouchableOpacity style={styles.smallBtn} onPress={() => clearAllItems(config)}>
            <Text style={styles.smallBtnText}>Clear</Text>
          </TouchableOpacity>
          <TouchableOpacity style={styles.smallBtnDanger} onPress={onUnpair}>
            <Text style={styles.smallBtnDangerText}>Unpair</Text>
          </TouchableOpacity>
        </View>
      </View>

      <View style={styles.composeCard}>
        <TextInput
          style={styles.textInput}
          value={draft}
          onChangeText={setDraft}
          placeholder="Type or paste text to send to PC..."
          placeholderTextColor="#64748b"
          multiline
        />
        <View style={styles.row}>
          <TouchableOpacity style={[styles.btn, { flex: 1 }]} onPress={handleSendDraft}>
            <Text style={styles.btnText}>Send</Text>
          </TouchableOpacity>
          <TouchableOpacity style={[styles.btn, styles.secondaryBtn]} onPress={handlePasteAndSend}>
            <Text style={styles.btnText}>Paste & Send</Text>
          </TouchableOpacity>
        </View>
        <View style={[styles.row, { marginTop: 8 }]}>
          <TouchableOpacity style={[styles.btn, styles.tealBtn, { flex: 1 }]} onPress={handlePickPhoto}>
            <Text style={styles.btnText}>Send Photo</Text>
          </TouchableOpacity>
          <TouchableOpacity style={[styles.btn, styles.tealBtn, { flex: 1 }]} onPress={handlePickFile}>
            <Text style={styles.btnText}>Send File</Text>
          </TouchableOpacity>
        </View>

        {showSettings && (
          <View style={styles.settingsDrawer}>
            <View style={styles.switchRow}>
              <Text style={styles.switchLabel}>Auto-copy laptop items to phone clipboard</Text>
              <Switch value={autoCopyFromPc} onValueChange={setAutoCopyFromPc} />
            </View>
            <View style={styles.switchRow}>
              <Text style={styles.switchLabel}>Auto-send phone clipboard (text & images) to PC</Text>
              <Switch value={autoSendOnOpen} onValueChange={setAutoSendOnOpen} />
            </View>
            {isBackgroundSyncSupported() && (
              <View style={styles.switchRow}>
                <Text style={styles.switchLabel}>Background sync service (PC → Phone)</Text>
                <Switch value={bgSyncEnabled} onValueChange={setBgSyncEnabled} />
              </View>
            )}
            {supportsDownloadFolder && (
              <TouchableOpacity
                style={styles.switchRow}
                onPress={async () => {
                  try {
                    if (await selectDownloadFolder(true)) showToast("Download folder updated");
                  } catch {
                    Alert.alert("Download folder", "Could not save your folder choice.");
                  }
                }}
              >
                <Text style={styles.switchLabel}>Change download folder</Text>
              </TouchableOpacity>
            )}
          </View>
        )}
      </View>

      <FlatList
        data={items}
        keyExtractor={(item) => item.id}
        renderItem={renderItem}
        contentContainerStyle={[styles.listContent, { paddingBottom: bottomInset + 28 }]}
        ListEmptyComponent={
          <Text style={styles.emptyText}>
            Copy anything on your PC or send from here — items sync in real time.
          </Text>
        }
      />

      {toast && (
        <View style={[styles.toast, { bottom: bottomInset + 14 }]}>
          <Text style={styles.toastText}>{toast}</Text>
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0b1120" },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingBottom: 12,
    backgroundColor: "#0f172a",
    borderBottomWidth: 1,
    borderBottomColor: "#1e293b",
    gap: 10,
  },
  headerBrand: { flex: 1, minWidth: 0 },
  headerTitle: { color: "#f8fafc", fontSize: 20, fontWeight: "800", letterSpacing: 0.2 },
  statusRow: { flexDirection: "row", alignItems: "center", gap: 6, marginTop: 3 },
  statusDot: { width: 8, height: 8, borderRadius: 4 },
  statusText: { fontSize: 12, fontWeight: "600", flexShrink: 1 },
  headerActions: { flexDirection: "row", gap: 6, flexShrink: 0 },
  smallBtn: {
    backgroundColor: "#1e293b",
    paddingHorizontal: 10,
    paddingVertical: 7,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "#334155",
  },
  smallBtnActive: {
    borderColor: "#3b82f6",
    backgroundColor: "rgba(37, 99, 235, 0.2)",
  },
  smallBtnText: { color: "#cbd5e1", fontSize: 12, fontWeight: "600" },
  smallBtnDanger: {
    backgroundColor: "rgba(239, 68, 68, 0.14)",
    paddingHorizontal: 10,
    paddingVertical: 7,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: "rgba(239, 68, 68, 0.35)",
  },
  smallBtnDangerText: { color: "#fca5a5", fontSize: 12, fontWeight: "600" },
  settingsDrawer: {
    marginTop: 10,
    paddingTop: 8,
    borderTopWidth: 1,
    borderTopColor: "#1f2937",
  },
  composeCard: {
    backgroundColor: "#111827",
    margin: 12,
    padding: 12,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: "#1f2937",
  },
  textInput: {
    backgroundColor: "#1e293b",
    color: "#f8fafc",
    borderRadius: 10,
    padding: 10,
    minHeight: 62,
    maxHeight: 120,
    fontSize: 14,
    borderWidth: 1,
    borderColor: "#334155",
    marginBottom: 10,
  },
  row: { flexDirection: "row", gap: 8 },
  btn: {
    backgroundColor: "#2563eb",
    paddingVertical: 11,
    paddingHorizontal: 14,
    borderRadius: 10,
    alignItems: "center",
  },
  secondaryBtn: { backgroundColor: "#334155" },
  tealBtn: { backgroundColor: "#0d9488" },
  btnText: { color: "#fff", fontWeight: "700", fontSize: 13 },
  switchRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginTop: 10,
  },
  switchLabel: { color: "#94a3b8", fontSize: 12, flex: 1, paddingRight: 10 },
  listContent: { paddingHorizontal: 12, paddingBottom: 40 },
  emptyText: { color: "#64748b", textAlign: "center", marginTop: 40, paddingHorizontal: 20 },
  itemCard: {
    backgroundColor: "#111827",
    borderRadius: 14,
    padding: 12,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: "#1f2937",
  },
  itemHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 8,
  },
  itemMetaRow: { flexDirection: "row", alignItems: "center", gap: 8, flex: 1 },
  badge: { paddingHorizontal: 7, paddingVertical: 2, borderRadius: 5 },
  badgeText: { backgroundColor: "#2563eb" },
  badgeImage: { backgroundColor: "#7c3aed" },
  badgeFile: { backgroundColor: "#0d9488" },
  badgeLabel: { color: "#fff", fontSize: 10, fontWeight: "700" },
  metaText: { color: "#94a3b8", fontSize: 11, flexShrink: 1 },
  deleteBtn: { color: "#94a3b8", fontSize: 15, paddingHorizontal: 6 },
  itemText: { color: "#f1f5f9", fontSize: 14, lineHeight: 20, marginBottom: 10 },
  previewImage: {
    width: "100%",
    height: 190,
    borderRadius: 10,
    backgroundColor: "#0f172a",
    marginBottom: 10,
  },
  fileName: { color: "#e2e8f0", fontSize: 14, fontWeight: "600", marginBottom: 10 },
  actionBtn: {
    backgroundColor: "#1e293b",
    borderWidth: 1,
    borderColor: "#334155",
    paddingVertical: 9,
    borderRadius: 9,
    alignItems: "center",
  },
  actionBtnText: { color: "#60a5fa", fontWeight: "700", fontSize: 13 },
  downloadBtn: {
    backgroundColor: "rgba(13, 148, 136, 0.16)",
    borderColor: "#0d9488",
  },
  downloadBtnText: { color: "#2dd4bf", fontWeight: "700", fontSize: 13 },
  syncedBadgeBox: {
    justifyContent: "center",
    alignItems: "center",
    paddingVertical: 8,
  },
  syncedStatusText: { color: "#34d399", fontSize: 12, fontWeight: "700" },
  progressBox: { marginBottom: 10 },
  progressTrack: {
    height: 6,
    backgroundColor: "#0f172a",
    borderRadius: 999,
    overflow: "hidden",
  },
  progressFill: {
    height: "100%",
    backgroundColor: "#14b8a6",
  },
  progressLabel: { color: "#94a3b8", fontSize: 11, marginTop: 4 },
  toast: {
    position: "absolute",
    bottom: 24,
    alignSelf: "center",
    backgroundColor: "#0f172a",
    borderWidth: 1,
    borderColor: "#334155",
    paddingHorizontal: 16,
    paddingVertical: 9,
    borderRadius: 999,
  },
  toastText: { color: "#fff", fontSize: 13, fontWeight: "600" },
});
