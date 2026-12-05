from __future__ import annotations

import os
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Optional

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw

from .config import (
    APP_NAME,
    AppConfig,
    get_lan_ip,
    is_startup_enabled,
    resource_path,
    set_startup_enabled,
)
from .models import ClipboardItem
from .server import ConnectionManager, build_pairing_url, generate_qr_image
from .store import ClipboardStore


def create_tray_icon_image(size: int = 64) -> Image.Image:
    icon_file = resource_path("web/icon.png")
    if icon_file.exists():
        try:
            return Image.open(icon_file).convert("RGBA").resize((size, size))
        except Exception:
            pass

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((2, 2, size - 2, size - 2), radius=14, fill=(37, 99, 235, 255))
    draw.rounded_rectangle((16, 14, size - 16, size - 12), radius=6, outline=(255, 255, 255, 255), width=4)
    draw.rounded_rectangle((22, 8, size - 22, 18), radius=3, fill=(255, 255, 255, 255))
    return img


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _format_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str).astimezone()
        return dt.strftime("%I:%M %p")
    except Exception:
        return ""


class ClipSyncGUI:
    """Modern CustomTkinter dashboard + Desktop System Tray / Menu Bar controller."""

    def __init__(
        self,
        config: AppConfig,
        store: ClipboardStore,
        manager: ConnectionManager,
        on_quit,
        start_minimized: bool = False,
    ) -> None:
        self.config = config
        self.store = store
        self.manager = manager
        self.on_quit = on_quit
        self._closing = False
        self._qr_ctk_image: Optional[ctk.CTkImage] = None
        self._thumb_refs: list[ctk.CTkImage] = []
        self._download_states: dict[str, dict] = {}

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME} — Phone & Laptop Sync")
        self.root.geometry("940x640")
        self.root.minsize(780, 520)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        if sys.platform == "win32":
            ico_path = resource_path("assets/icon.ico")
            if ico_path.exists():
                try:
                    self.root.iconbitmap(str(ico_path))
                except Exception:
                    pass
        else:
            png_path = resource_path("web/icon.png")
            if png_path.exists():
                try:
                    from PIL import ImageTk

                    self._window_icon_ref = ImageTk.PhotoImage(file=str(png_path))
                    self.root.iconphoto(True, self._window_icon_ref)
                except Exception:
                    pass

        self._build_layout()
        self._refresh_pairing_card()
        self._refresh_items()

        self.store.subscribe(self._on_store_event)
        self.manager.on_count_change = self._on_clients_changed

        self.tray_icon: Optional[pystray.Icon] = None
        try:
            self.tray_icon = self._create_tray()
            self.tray_icon.run_detached()
        except Exception:
            self.tray_icon = None

        if start_minimized:
            self.root.after(50, self.hide_to_tray)

    def _create_tray(self) -> pystray.Icon:
        menu = pystray.Menu(
            pystray.MenuItem("Open ClipSync", self._tray_show, default=True),
            pystray.MenuItem(
                lambda _item: "Resume Sync" if self.store.paused else "Pause Sync",
                self._tray_toggle_pause,
            ),
            pystray.MenuItem("Open Web Companion", self._tray_open_web),
            pystray.MenuItem("Open Received Folder", self._tray_open_folder),
            pystray.MenuItem("Change Download Folder", lambda *_: self.root.after(0, self._choose_download_folder)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._tray_quit),
        )
        return pystray.Icon(
            APP_NAME,
            create_tray_icon_image(),
            f"{APP_NAME} ({get_lan_ip()}:{self.config.port})",
            menu,
        )

    def _build_layout(self) -> None:
        self.root.grid_columnconfigure(0, weight=0)
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # Left sidebar: Pairing & Controls
        sidebar = ctk.CTkFrame(self.root, width=300, corner_radius=12)
        sidebar.grid(row=0, column=0, padx=(14, 7), pady=14, sticky="nsew")
        sidebar.grid_propagate(False)

        ctk.CTkLabel(
            sidebar,
            text="ClipSync",
            font=ctk.CTkFont(size=22, weight="bold"),
        ).pack(pady=(16, 2), padx=16, anchor="w")

        self.status_label = ctk.CTkLabel(
            sidebar,
            text="Ready • 0 phone(s) connected",
            text_color="#60A5FA",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.status_label.pack(padx=16, pady=(0, 10), anchor="w")

        # QR Card
        qr_frame = ctk.CTkFrame(sidebar, fg_color="#FFFFFF", corner_radius=12)
        qr_frame.pack(padx=16, pady=6)
        self.qr_label = ctk.CTkLabel(qr_frame, text="")
        self.qr_label.pack(padx=10, pady=10)

        ctk.CTkLabel(
            sidebar,
            text="Scan QR with phone camera or ClipSync app",
            font=ctk.CTkFont(size=11),
            text_color="#9CA3AF",
        ).pack(pady=(4, 6))

        self.url_label = ctk.CTkLabel(
            sidebar,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            wraplength=260,
        )
        self.url_label.pack(padx=14, pady=(2, 2))

        self.pin_label = ctk.CTkLabel(
            sidebar,
            text="",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#34D399",
        )
        self.pin_label.pack(padx=14, pady=(0, 8))

        btn_row = ctk.CTkFrame(sidebar, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=4)
        ctk.CTkButton(btn_row, text="Copy Link", width=124, command=self._copy_url).pack(
            side="left", padx=(0, 6)
        )
        ctk.CTkButton(
            btn_row,
            text="New PIN",
            width=124,
            fg_color="#374151",
            hover_color="#4B5563",
            command=self._rotate_credentials,
        ).pack(side="right")

        ctk.CTkButton(sidebar, text="Approve nearby phone", command=self._approve_nearby_phone).pack(
            fill="x", padx=16, pady=4
        )

        # Toggles
        toggles_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        toggles_frame.pack(fill="x", padx=16, pady=(14, 6))

        self.sync_var = ctk.BooleanVar(value=not self.store.paused)
        self.sync_switch = ctk.CTkSwitch(
            toggles_frame,
            text="Auto-Sync PC Clipboard",
            variable=self.sync_var,
            command=self._toggle_sync,
        )
        self.sync_switch.pack(anchor="w", pady=6)

        startup_label = "Start at Login" if sys.platform == "darwin" else "Start with Windows"
        self.startup_var = ctk.BooleanVar(value=is_startup_enabled())
        self.startup_switch = ctk.CTkSwitch(
            toggles_frame,
            text=startup_label,
            variable=self.startup_var,
            command=self._toggle_startup,
        )
        self.startup_switch.pack(anchor="w", pady=6)

        # Bottom utility buttons
        ctk.CTkButton(
            sidebar,
            text="Open Received Files Folder",
            fg_color="#1F2937",
            hover_color="#374151",
            command=self._open_downloads_folder,
        ).pack(fill="x", padx=16, pady=(14, 6))

        ctk.CTkButton(
            sidebar,
            text="Minimize to Tray",
            fg_color="#1F2937",
            hover_color="#374151",
            command=self.hide_to_tray,
        ).pack(fill="x", padx=16, pady=(0, 6))

        ctk.CTkButton(
            sidebar,
            text="Quit ClipSync",
            fg_color="#7F1D1D",
            hover_color="#991B1B",
            command=self.quit_app,
        ).pack(fill="x", padx=16, pady=(0, 14))

        # Right main panel: Quick Send & Live History
        main_panel = ctk.CTkFrame(self.root, corner_radius=12)
        main_panel.grid(row=0, column=1, padx=(7, 14), pady=14, sticky="nsew")
        main_panel.grid_rowconfigure(2, weight=1)
        main_panel.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(main_panel, fg_color="transparent")
        header.grid(row=0, column=0, padx=16, pady=(14, 6), sticky="ew")
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Shared Clipboard Feed",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            header,
            text="Clear All",
            width=84,
            height=28,
            fg_color="#374151",
            hover_color="#4B5563",
            command=self.store.clear_history,
        ).grid(row=0, column=1, sticky="e")

        # Quick Send bar
        compose = ctk.CTkFrame(main_panel, fg_color="transparent")
        compose.grid(row=1, column=0, padx=16, pady=(4, 10), sticky="ew")
        compose.grid_columnconfigure(0, weight=1)

        self.quick_entry = ctk.CTkEntry(
            compose,
            placeholder_text="Type or paste text/link to send to your phone...",
            height=38,
        )
        self.quick_entry.grid(row=0, column=0, padx=(0, 8), sticky="ew")
        self.quick_entry.bind("<Return>", lambda _e: self._send_quick_text())

        ctk.CTkButton(compose, text="Send", width=76, height=38, command=self._send_quick_text).grid(
            row=0, column=1, padx=(0, 6)
        )
        ctk.CTkButton(
            compose,
            text="Send File",
            width=92,
            height=38,
            fg_color="#0F766E",
            hover_color="#115E59",
            command=self._send_file_dialog,
        ).grid(row=0, column=2)

        # Scrollable History Feed
        self.feed_frame = ctk.CTkScrollableFrame(main_panel, corner_radius=10)
        self.feed_frame.grid(row=2, column=0, padx=16, pady=(0, 14), sticky="nsew")
        self.feed_frame.grid_columnconfigure(0, weight=1)

    def _refresh_pairing_card(self) -> None:
        ip = get_lan_ip()
        full_url = build_pairing_url(self.config, ip)
        short_url = f"http://{ip}:{self.config.port}"
        qr_img = generate_qr_image(full_url, box_size=6)
        self._qr_ctk_image = ctk.CTkImage(light_image=qr_img, dark_image=qr_img, size=(176, 176))
        self.qr_label.configure(image=self._qr_ctk_image)
        self.url_label.configure(text=short_url)
        self.pin_label.configure(text=f"PIN: {self.config.pin}")

    def _on_store_event(self, event: str, _payload: dict) -> None:
        if self._closing:
            return
        if event in ("new_item", "delete_item", "clear_history"):
            self.root.after(0, self._refresh_items)
        elif event == "status":
            self.root.after(0, lambda: self.sync_var.set(not self.store.paused))

    def _on_clients_changed(self, devices: list[str]) -> None:
        if self._closing:
            return

        def _update():
            count = len(devices)
            state = "Paused" if self.store.paused else "Live"
            color = "#FBBF24" if self.store.paused else ("#34D399" if count > 0 else "#60A5FA")
            self.status_label.configure(
                text=f"{state} • {count} device(s) connected",
                text_color=color,
            )

        self.root.after(0, _update)

    def _refresh_items(self) -> None:
        for child in self.feed_frame.winfo_children():
            child.destroy()
        self._thumb_refs.clear()

        items = self.store.list_items()
        if not items:
            ctk.CTkLabel(
                self.feed_frame,
                text="Copy anything (text, link, screenshot, or file) on your PC or Phone — it will appear here instantaneously.",
                text_color="#9CA3AF",
                wraplength=460,
                justify="center",
            ).pack(pady=48, padx=20)
            return

        for idx, item in enumerate(items):
            self._render_item_card(item, idx)

    def _render_item_card(self, item: ClipboardItem, row: int) -> None:
        card = ctk.CTkFrame(self.feed_frame, corner_radius=10, fg_color="#1F2937")
        card.grid(row=row, column=0, padx=4, pady=5, sticky="ew")
        card.grid_columnconfigure(0, weight=1)

        meta_row = ctk.CTkFrame(card, fg_color="transparent")
        meta_row.grid(row=0, column=0, padx=12, pady=(8, 2), sticky="ew")

        badge_colors = {"text": "#2563EB", "image": "#7C3AED", "file": "#0D9488"}
        ctk.CTkLabel(
            meta_row,
            text=item.type.upper(),
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=badge_colors.get(item.type, "#374151"),
            corner_radius=6,
            padx=8,
            pady=2,
        ).pack(side="left")

        ctk.CTkLabel(
            meta_row,
            text=f"{item.source_device} • {_format_size(item.size)} • {_format_time(item.created_at)}",
            font=ctk.CTkFont(size=11),
            text_color="#9CA3AF",
        ).pack(side="left", padx=8)

        # Actions
        ctk.CTkButton(
            meta_row,
            text="✕",
            width=26,
            height=24,
            fg_color="#374151",
            hover_color="#991B1B",
            command=lambda i=item.id: self.store.delete_item(i),
        ).pack(side="right", padx=(4, 0))

        is_incoming = item.source_device != self.config.device_name
        if is_incoming and item.type in ("text", "image"):
            ctk.CTkLabel(
                meta_row,
                text="✓ Synced to clipboard",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color="#34D399",
            ).pack(side="right", padx=(6, 0))
        elif not is_incoming and row > 0:
            ctk.CTkButton(
                meta_row,
                text="Copy",
                width=58,
                height=24,
                command=lambda i=item.id: self.store.copy_item_to_pc_clipboard(i),
            ).pack(side="right", padx=(4, 0))

        has_file = bool(item.file_path and Path(item.file_path).exists())
        dl_btn = None
        if has_file:
            dl_state = self._download_states.get(item.id)
            if item.type in ("file", "image"):
                dl_btn_text = "Downloading..." if (dl_state and dl_state.get("active")) else (
                    "Saved ✓" if (dl_state and dl_state.get("done")) else "Download"
                )
                dl_btn = ctk.CTkButton(
                    meta_row,
                    text=dl_btn_text,
                    width=84,
                    height=24,
                    fg_color="#0D9488",
                    hover_color="#0F766E",
                    state="disabled" if (dl_state and dl_state.get("active")) else "normal",
                )
                dl_btn.pack(side="right", padx=(4, 0))
            ctk.CTkButton(
                meta_row,
                text="Open",
                width=56,
                height=24,
                fg_color="#374151",
                hover_color="#4B5563",
                command=lambda p=item.file_path: self._open_file(p),
            ).pack(side="right")

        # Body
        if item.type == "text":
            preview = item.content if len(item.content) <= 500 else item.content[:500] + "..."
            ctk.CTkLabel(
                card,
                text=preview,
                justify="left",
                anchor="w",
                wraplength=520,
                font=ctk.CTkFont(size=13),
            ).grid(row=1, column=0, padx=12, pady=(2, 10), sticky="w")
        elif item.type == "image" and item.file_path and Path(item.file_path).exists():
            try:
                with Image.open(item.file_path) as im:
                    im_copy = im.copy()
                im_copy.thumbnail((320, 160))
                ctk_thumb = ctk.CTkImage(light_image=im_copy, dark_image=im_copy, size=im_copy.size)
                self._thumb_refs.append(ctk_thumb)
                ctk.CTkLabel(card, image=ctk_thumb, text="").grid(
                    row=1, column=0, padx=12, pady=(4, 6), sticky="w"
                )
            except Exception:
                pass
            ctk.CTkLabel(
                card,
                text=item.content,
                font=ctk.CTkFont(size=12),
                text_color="#D1D5DB",
            ).grid(row=2, column=0, padx=12, pady=(0, 8), sticky="w")
        else:
            ctk.CTkLabel(
                card,
                text=f"📄 {item.content}",
                font=ctk.CTkFont(size=13, weight="bold"),
                anchor="w",
            ).grid(row=1, column=0, padx=12, pady=(4, 10), sticky="w")

        # Download progress bar area (shown when Download clicked)
        if has_file and item.type in ("file", "image") and dl_btn is not None:
            progress_frame = ctk.CTkFrame(card, fg_color="transparent")
            progress_bar = ctk.CTkProgressBar(progress_frame, height=8)
            progress_bar.set(0)
            progress_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))
            progress_lbl = ctk.CTkLabel(
                progress_frame,
                text="",
                font=ctk.CTkFont(size=11),
                text_color="#9CA3AF",
            )
            progress_lbl.pack(side="right")

            dl_state = self._download_states.get(item.id)
            if dl_state and (dl_state.get("active") or dl_state.get("done")):
                progress_frame.grid(row=3, column=0, padx=12, pady=(0, 10), sticky="ew")
                progress_bar.set(dl_state.get("progress", 0.0))
                progress_lbl.configure(text=dl_state.get("status", ""))

            dl_btn.configure(
                command=lambda i=item.id, b=dl_btn, pf=progress_frame, pb=progress_bar, pl=progress_lbl: self._start_download(
                    i, b, pf, pb, pl
                )
            )

    def _start_download(
        self,
        item_id: str,
        btn: ctk.CTkButton,
        progress_frame: ctk.CTkFrame,
        progress_bar: ctk.CTkProgressBar,
        progress_lbl: ctk.CTkLabel,
    ) -> None:
        if self._download_states.get(item_id, {}).get("active"):
            return
        if not self.config.download_destination and not self._choose_download_folder():
            return
        self._download_states[item_id] = {"active": True, "done": False, "progress": 0.0, "status": "0%"}
        btn.configure(text="Downloading...", state="disabled")
        progress_frame.grid(row=3, column=0, padx=12, pady=(0, 10), sticky="ew")
        progress_bar.set(0.0)
        progress_lbl.configure(text="0%")

        def _update_ui(ratio: float, text: str, finished: bool = False, saved: bool = False) -> None:
            if self._closing:
                return
            state = self._download_states.setdefault(item_id, {})
            state["progress"] = ratio
            state["status"] = text
            state["active"] = not finished
            state["done"] = saved
            try:
                if progress_bar.winfo_exists():
                    progress_bar.set(ratio)
                if progress_lbl.winfo_exists():
                    progress_lbl.configure(text=text)
                if finished and btn.winfo_exists():
                    btn.configure(text="Saved ✓" if saved else "Download", state="normal")
            except Exception:
                pass

        def _worker() -> None:
            def _on_progress(copied: int, total: int) -> None:
                ratio = (copied / total) if total > 0 else 1.0
                pct = int(ratio * 100)
                self.root.after(
                    0,
                    lambda r=ratio, t=f"{pct}% ({_format_size(copied)} / {_format_size(total)})": _update_ui(r, t, False),
                )

            try:
                dest = self.store.save_item_to_downloads(item_id, progress_cb=_on_progress)
            except OSError:
                self.root.after(0, lambda: _update_ui(0.0, "Cannot write to the download folder", True))
                return
            if dest:
                self.root.after(
                    0,
                    lambda name=dest.name: _update_ui(
                        1.0,
                        f"100% • Saved {name}",
                        True,
                        True,
                    ),
                )
            else:
                self.root.after(0, lambda: _update_ui(0.0, "Download failed", True))

        threading.Thread(target=_worker, daemon=True).start()

    def _copy_url(self) -> None:
        url = build_pairing_url(self.config)
        self.store.clipboard.write_text(url)

    def _rotate_credentials(self) -> None:
        if messagebox.askyesno(
            "Reset Pairing PIN & Token",
            "Existing paired phones will need to scan the new QR code or enter the new PIN. Continue?",
        ):
            self.manager.nearby_pairing.clear()
            self.config.rotate_credentials()
            self._refresh_pairing_card()

    def _toggle_sync(self) -> None:
        paused = not self.sync_var.get()
        self.store.set_paused(paused)
        self._on_clients_changed(self.manager.connected_devices())

    def _approve_nearby_phone(self) -> None:
        pairing = self.manager.nearby_pairing
        request = pairing.pending()
        if not request:
            messagebox.showinfo("Nearby pairing", "Tap Join nearby PC on your Android phone first.", parent=self.root)
            return
        approved = messagebox.askyesno(
            "Approve nearby phone",
            f"Does your ClipSync phone screen show {request.code}?\n\n"
            "Approve only if the code matches and you requested this connection.",
            default=messagebox.NO,
            parent=self.root,
        )
        pairing.decide(request, approved)

    def _toggle_startup(self) -> None:
        enabled = self.startup_var.get()
        if not set_startup_enabled(enabled):
            messagebox.showwarning("Startup", "Could not update login startup setting.")
            self.startup_var.set(is_startup_enabled())
        elif sys.platform == "win32":
            self.config.windows_startup_configured = True
            self.config.save()

    def _send_quick_text(self) -> None:
        txt = self.quick_entry.get().strip()
        if not txt:
            return
        self.quick_entry.delete(0, "end")
        self.store.add_text(txt, source_device=self.config.device_name, write_to_pc_clipboard=True)

    def _send_file_dialog(self) -> None:
        file_path = filedialog.askopenfilename(title="Select file or image to sync to phone")
        if not file_path:
            return
        self.store.add_local_file(
            Path(file_path),
            source_device=self.config.device_name,
            write_to_pc_clipboard=False,
        )

    def _open_file(self, path_str: str) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path_str)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path_str])
            else:
                subprocess.Popen(["xdg-open", path_str])
        except Exception:
            pass

    def _open_downloads_folder(self) -> None:
        self._open_file(self.config.download_destination or str(self.config.storage_dir))

    def _choose_download_folder(self) -> bool:
        folder = filedialog.askdirectory(
            parent=self.root,
            title="Choose ClipSync download folder",
            initialdir=self.config.download_destination or str(self.config.storage_dir),
            mustexist=True,
        )
        if not folder:
            return False
        previous = self.config.download_destination
        self.config.download_destination = folder
        try:
            self.config.save()
        except OSError:
            self.config.download_destination = previous
            messagebox.showerror("Download folder", "Could not save your folder choice.", parent=self.root)
            return False
        return True

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide_to_tray(self) -> None:
        self.root.withdraw()

    def _tray_show(self, _icon=None, _item=None) -> None:
        self.root.after(0, self.show_window)

    def _tray_toggle_pause(self, _icon=None, _item=None) -> None:
        def _toggle():
            self.store.set_paused(not self.store.paused)
            self._on_clients_changed(self.manager.connected_devices())

        self.root.after(0, _toggle)

    def _tray_open_web(self, _icon=None, _item=None) -> None:
        webbrowser.open(build_pairing_url(self.config))

    def _tray_open_folder(self, _icon=None, _item=None) -> None:
        self._open_downloads_folder()

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.root.after(0, self.quit_app)

    def quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        try:
            self.on_quit()
        finally:
            self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
