import { NativeModules, PermissionsAndroid, Platform } from "react-native";
import { PairingConfig } from "../types/clipboard";

interface ClipSyncBackgroundNative {
  discover(token: string): Promise<string | null>;
  nearbyPcs(): Promise<string[]>;
  startService(
    baseUrl: string,
    token: string,
    pcName: string,
    deviceLabel: string
  ): Promise<boolean>;
  stopService(): Promise<boolean>;
  isRunning(): Promise<boolean>;
}

const nativeMod = NativeModules.ClipSyncBackground as ClipSyncBackgroundNative | undefined;

export const supportsNearbyPairing = typeof nativeMod?.nearbyPcs === "function";

export async function findNearbyPcs(): Promise<string[]> {
  return (await nativeMod?.nearbyPcs?.()) ?? [];
}

export async function discoverPairedPc(token: string): Promise<string | null> {
  return (await nativeMod?.discover?.(token)) ?? null;
}

export function isBackgroundSyncSupported(): boolean {
  return Platform.OS === "android" && Boolean(nativeMod);
}

export async function ensureNotificationPermission(): Promise<void> {
  if (Platform.OS !== "android" || Platform.Version < 33) return;
  try {
    await PermissionsAndroid.request(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS);
  } catch {
    // User can still run foreground service even if notification is hidden
  }
}

export async function startBackgroundSync(
  config: PairingConfig,
  deviceLabel: string
): Promise<boolean> {
  if (!isBackgroundSyncSupported() || !nativeMod) return false;
  await ensureNotificationPermission();
  return nativeMod.startService(config.baseUrl, config.token, config.pcName, deviceLabel);
}

export async function stopBackgroundSync(): Promise<boolean> {
  if (!isBackgroundSyncSupported() || !nativeMod) return false;
  return nativeMod.stopService();
}

export async function isBackgroundSyncRunning(): Promise<boolean> {
  if (!isBackgroundSyncSupported() || !nativeMod) return false;
  try {
    return await nativeMod.isRunning();
  } catch {
    return false;
  }
}
