import AsyncStorage from "@react-native-async-storage/async-storage";
import * as FileSystem from "expo-file-system";
import { NativeModules } from "react-native";

const KEY = "clipsync_download_folder";
const native = NativeModules.ClipSyncBackground as undefined | {
  hasDownloadFolder(uri: string): Promise<boolean>;
  saveDownload(folder: string, source: string, name: string, mime: string): Promise<string>;
  openDownload(uri: string, mime: string): Promise<boolean>;
};

export const supportsDownloadFolder = typeof native?.saveDownload === "function";

let selecting: Promise<string | null> | undefined;

export function selectDownloadFolder(change = false): Promise<string | null> {
  if (!selecting) {
    selecting = (async () => {
      const saved = await AsyncStorage.getItem(KEY);
      if (!change && saved && await native?.hasDownloadFolder(saved)) return saved;
      const selection = await FileSystem.StorageAccessFramework.requestDirectoryPermissionsAsync();
      if (!selection.granted) return null;
      await AsyncStorage.setItem(KEY, selection.directoryUri);
      return selection.directoryUri;
    })().finally(() => { selecting = undefined; });
  }
  return selecting;
}

export async function saveToDownloadFolder(folder: string, source: string, name: string, mime: string) {
  if (!native) throw new Error("Download folder is unavailable.");
  return native.saveDownload(folder, source, name, mime || "application/octet-stream");
}

export async function openSavedDownload(uri: string, mime: string) {
  await native?.openDownload(uri, mime || "application/octet-stream");
}
