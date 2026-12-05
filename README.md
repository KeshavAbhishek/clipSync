# ClipSync — Phone & Laptop Clipboard Sync

**ClipSync** is a lightweight, private clipboard and file-sync tool for **Windows** and **Android** (with an instant browser companion for **iOS/Android**). Anything you copy on your laptop—text, URLs, screenshots, or files—syncs to your phone over local Wi-Fi, and anything you copy or share on your phone syncs straight to your Windows clipboard with **zero cloud servers or accounts**.

---

## Download & Quick Start

Download the latest **`ClipSync.exe`** (Windows) and **`ClipSync.apk`** (Android) from the **[Releases](../../releases)** page.

### 1. Laptop Setup (Windows)
1. Save **`ClipSync.exe`** in a permanent folder and double-click it. On first launch, ClipSync registers itself to start in the tray when you sign in to Windows. You can turn this off with **Start with Windows** in ClipSync.
2. If **Windows Defender Firewall** prompts on first launch, click **Allow** for **Private networks** so your phone on the same Wi-Fi can connect.
3. ClipSync opens with a **QR code**, **LAN address**, and **6-digit PIN**, and keeps running silently in the **Windows System Tray** when minimized/closed.

### 2. Mobile Setup (Android)
1. Download **`ClipSync.apk`** on your Android phone and install it (enable *"Install unknown apps"* if prompted).
2. Make sure your phone and laptop are on the **same Wi-Fi network**.
3. Open **ClipSync** → tap **Scan QR Code on PC** (or enter the IP & 6-digit PIN manually).
4. Allow notifications when prompted so the background sync service stays active.

For setup without typing, tap **Join nearby PC** in the Android app, then click **Approve nearby phone** in ClipSync on Windows. Check that the codes shown on both devices match and approve on the PC.

Pair once. When both devices return to the same Wi-Fi, the Android app reconnects to the paired PC automatically, even if its local IP address changes. Keep the Android background sync service enabled for reconnection while the app is in the background. If Android stops the service, reopen ClipSync to resume.

> **Using an iPhone or don't want to install an APK?** Simply scan the PC's QR code with your phone's default Camera app to open the built-in **Web/PWA Companion** directly in Safari or Chrome.

The first time you select **Download** in the Windows or Android app, choose a folder on that device. ClipSync remembers it for later downloads. Use **Change Download Folder** in the Windows tray menu or **Change download folder** in Android settings to pick a different location.

---

## Features

- **Simultaneous Text & URL Sync**: Copy on PC (`Ctrl + C`) → immediately ready on your phone's clipboard (even while ClipSync is minimized on Android). Copy on phone → immediately ready on Windows (`Ctrl + V`).
- **Screenshots & Photos**: Capture a screenshot on Windows (`Win + Shift + S` / `PrintScreen`) or copy/pick a photo on your phone and paste it directly on the other device (`CF_DIB` on Windows).
- **File Sharing with Live Progress**: Copy small files in Windows File Explorer (`Ctrl + C`, up to 25 MB) or send files from your phone (up to 50 MB). Click **Download** on either device to save with a live progress bar.
- **Background Sync on Android**: Uses a native Android Foreground Service (`ClipSync Active` notification) to keep receiving laptop clipboard updates while minimized.
- **No Redundant Copy Buttons**: Items automatically synced to your clipboard show a `✓ Synced to clipboard` badge instead of cluttering the feed with extra Copy buttons.
- **100% Local & Private**: All traffic stays on your Wi-Fi, protected by a 6-digit pairing PIN and random token (rotatable anytime via **New PIN**).

---

## How It Works

```mermaid
flowchart LR
    subgraph PC["Windows Laptop (ClipSync.exe)"]
        W["Clipboard Watcher\n(Sequence Debounce + Pixel Hash)"]
        WC["Win32 Clipboard\n(Text / Image DIB / File Drop)"]
        S["Local FastAPI + WebSocket Server (:8765)"]
        GUI["Desktop Dashboard & System Tray"]
        W --> S
        S --> WC
        S <--> GUI
    end

    subgraph Phone["Android App (ClipSync.apk)"]
        BG["Foreground Service\n(OkHttp WebSocket)"]
        UI["Mobile UI\n(AppState + Clipboard Listener)"]
        CM["Android Clipboard & Storage"]
        BG --> CM
        UI <--> CM
    end

    S <-->|"Local Wi-Fi (WS + HTTP)"| BG
    S <-->|"Local Wi-Fi (WS + HTTP)"| UI
```

1. **Pairing**: The PC app detects your LAN IPv4 address (`192.168.x.x` / `10.x.x.x`), starts a local HTTP + WebSocket server on port `8765`, and displays a pairing QR code + 6-digit PIN.
2. **PC → Phone**: A low-overhead Win32 clipboard watcher (`GetClipboardSequenceNumber`) debounces multi-stage screenshot writes, deduplicates via SHA-256 / RGBA pixel hashing, and broadcasts updates over WebSockets. On Android, the native Foreground Service writes incoming text/images directly to Android's `ClipboardManager`.
3. **Phone → PC**: Copying text or images while ClipSync is open—or switching back to ClipSync after copying in another app—pushes the item to the PC server, which writes it straight onto the Windows clipboard without echoing it back.

*(Note: Android 10+ and iOS block apps from silently reading the clipboard while completely backgrounded, so **Phone → PC** sync triggers when ClipSync is open or when you switch back to it; **PC → Phone** runs in the background on Android via the Foreground Service.)*

---

## Main Tech Stack

- **Windows Desktop App (`Laptop/`)**: Python 3.14, FastAPI, Uvicorn, WebSockets, CustomTkinter, `pystray`, Pillow, `qrcode`, Win32 `ctypes` (`user32` / `kernel32` / `shell32`), packaged into a standalone binary via **PyInstaller**.
- **Android Mobile App (`Mobile/`)**: React Native (`0.76.9`), Expo SDK 52, TypeScript, `expo-camera`, `expo-clipboard`, `expo-file-system`, `expo-image-picker`, `expo-document-picker`, `expo-sharing`, `react-native-safe-area-context`.
- **Android Background Engine**: Custom Expo config plugins generating a native Kotlin `ClipSyncForegroundService` (`foregroundServiceType="dataSync"`), `OkHttp3` WebSockets, and `FileProvider`.
- **Built-in Web/PWA Companion**: HTML/CSS/JS served directly from `ClipSync.exe` with WebSockets, `XMLHttpRequest` download progress, and Service Worker support.

---

## Troubleshooting

- **Phone can't connect after scanning QR code**: Ensure both devices are on the same Wi-Fi (not Guest Wi-Fi with client/AP isolation) and allow `ClipSync.exe` through Windows Firewall on **Private** networks.
- **Replacing an older APK**: If an installation fails with a package conflict, uninstall the old ClipSync app first before installing the new `ClipSync.apk`.
- **Downloaded files location**: Files downloaded on Windows are saved to `Downloads\ClipSync`.

---

<details>
<summary><strong>For Developers: Project Structure & Building from Source</strong></summary>

### Project Structure
```text
Phone_Laptop_Sync/
├── LICENSE
├── README.md
├── .gitignore
├── scripts/
│   ├── build-windows-exe.ps1    # Builds standalone Laptop/dist/ClipSync.exe
│   ├── build-android-apk.ps1    # Builds Mobile/dist/ClipSync.apk locally (arm64-v8a)
│   └── build-android-eas.ps1    # Builds Android APK via Expo EAS Cloud
├── Laptop/
│   ├── main.py                  # App entry point (single-instance mutex, tray + server)
│   ├── requirements.txt
│   ├── app/                     # config, models, win_clipboard, watcher, store, server, gui
│   ├── web/                     # Built-in Web/PWA companion
│   ├── assets/
│   └── tests/                   # pytest suite
└── Mobile/
    ├── App.tsx
    ├── app.json
    ├── eas.json
    ├── plugins/                 # withCleartextTraffic.js & withBackgroundSync.js
    └── src/
        ├── types/               # clipboard.ts
        ├── services/            # syncApi.ts & backgroundSync.ts
        └── screens/             # PairingScreen.tsx & ClipboardSyncScreen.tsx
```

### Build Windows `.exe`
```powershell
cd Laptop
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File ..\scripts\build-windows-exe.ps1
```

### Build Android `.apk`
```powershell
cd Mobile
npm install
# Local Gradle build (requires Java 17 + Android SDK):
powershell -ExecutionPolicy Bypass -File ..\scripts\build-android-apk.ps1
# Or cloud build via Expo EAS:
powershell -ExecutionPolicy Bypass -File ..\scripts\build-android-eas.ps1
```

### Run Tests
```powershell
cd Laptop; .\.venv\Scripts\python.exe -m pytest -v
cd Mobile; npx tsc --noEmit
```

</details>
