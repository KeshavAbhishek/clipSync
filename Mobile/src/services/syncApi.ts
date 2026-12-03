import { Platform } from "react-native";
import { PairingConfig } from "../types/clipboard";

export const DEVICE_LABEL = Platform.OS === "ios" ? "iPhone" : Platform.OS === "android" ? "Android" : "Mobile";

export function parsePairingUrl(rawUrl: string): { baseUrl: string; token: string } | null {
  try {
    const u = new URL(rawUrl.trim());
    const token = u.searchParams.get("token");
    if (!token) return null;
    const baseUrl = `${u.protocol}//${u.host}`;
    return { baseUrl, token };
  } catch {
    return null;
  }
}

export async function verifyHealth(baseUrl: string): Promise<{ ok: boolean; device_name?: string }> {
  const clean = baseUrl.replace(/\/+$/, "");
  const res = await fetch(`${clean}/api/health`);
  if (!res.ok) throw new Error(`Server returned ${res.status}`);
  return res.json();
}

export async function pairWithPin(baseUrl: string, pin: string): Promise<PairingConfig> {
  const clean = baseUrl.replace(/\/+$/, "");
  const res = await fetch(`${clean}/api/pair`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pin: pin.trim(), device_name: DEVICE_LABEL }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Pairing failed");
  }
  const data = await res.json();
  return {
    baseUrl: clean,
    token: data.token,
    pcName: data.device_name || "PC",
  };
}

export async function pushText(cfg: PairingConfig, text: string): Promise<void> {
  const res = await fetch(`${cfg.baseUrl}/api/text`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${cfg.token}`,
    },
    body: JSON.stringify({ text, source_device: DEVICE_LABEL }),
  });
  if (!res.ok) throw new Error("Failed to send text");
}

export async function uploadFileUri(
  cfg: PairingConfig,
  uri: string,
  name: string,
  mimeType: string
): Promise<void> {
  const form = new FormData();
  form.append("file", {
    uri,
    name,
    type: mimeType || "application/octet-stream",
  } as unknown as Blob);
  form.append("source_device", DEVICE_LABEL);

  const res = await fetch(`${cfg.baseUrl}/api/upload`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${cfg.token}`,
    },
    body: form,
  });
  if (!res.ok) throw new Error("Upload failed");
}

export async function deleteItem(cfg: PairingConfig, id: string): Promise<void> {
  await fetch(`${cfg.baseUrl}/api/items/${id}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${cfg.token}` },
  });
}

export async function clearAllItems(cfg: PairingConfig): Promise<void> {
  await fetch(`${cfg.baseUrl}/api/items`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${cfg.token}` },
  });
}

export function buildWebSocketUrl(cfg: PairingConfig): string {
  const wsBase = cfg.baseUrl.replace(/^http:/i, "ws:").replace(/^https:/i, "wss:");
  return `${wsBase}/ws?token=${encodeURIComponent(cfg.token)}&device=${encodeURIComponent(DEVICE_LABEL)}`;
}
