export type ItemType = "text" | "image" | "file";

export interface ClipboardItem {
  id: string;
  type: ItemType;
  content: string;
  mime_type: string;
  size: number;
  sha256: string;
  source_device: string;
  created_at: string;
  file_url: string | null;
}

export interface PairingConfig {
  baseUrl: string;
  token: string;
  pcName: string;
}
