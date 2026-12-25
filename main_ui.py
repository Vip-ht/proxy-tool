"""Windows Desktop GUI (Tkinter) for managing ADB devices and box_for_magisk proxies."""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Callable

from adb_manager import AdbManager, DeviceInfo
from config_generator import REQUIRED_SETTINGS_INI
from proxy_parser import (
    SUPPORTED_PROTOCOLS,
    ProxyConfig,
    parse_proxy_file,
    parse_proxy_string,
)
from state_store import StateStore

APP_TITLE = "ADB Proxy Manager — Box for Root (Mihomo)"
DOWNLOADS_DIR = Path(__file__).resolve().parent / "downloads"


class ProxyConfigDialog(tk.Toplevel):
    """Pop-up dialog for configuring proxy protocol, quick input, and individual fields."""

    def __init__(
        self,
        parent: tk.Misc,
        target_serials: list[str],
        initial_proxy: ProxyConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Cấu hình Proxy (Mihomo / tproxy)")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.result: dict[str, Any] | None = None
        self._syncing = False

        proto_init = initial_proxy.protocol if initial_proxy else "socks5"
        if proto_init not in SUPPORTED_PROTOCOLS:
            proto_init = "socks5"

        self.protocol_var = tk.StringVar(value=proto_init)
        self.quick_var = tk.StringVar(
            value=initial_proxy.to_quick_string() if initial_proxy else ""
        )
        self.host_var = tk.StringVar(value=initial_proxy.host if initial_proxy else "")
        self.port_var = tk.StringVar(
            value=str(initial_proxy.port) if initial_proxy and initial_proxy.port else ""
        )
        self.user_var = tk.StringVar(value=initial_proxy.username if initial_proxy else "")
        self.pass_var = tk.StringVar(value=initial_proxy.password if initial_proxy else "")
        self.udp_var = tk.BooleanVar(
            value=initial_proxy.udp if initial_proxy else (proto_init == "socks5")
        )
        self.ensure_settings_var = tk.BooleanVar(value=True)
        self.verify_ip_var = tk.BooleanVar(value=True)
        self.show_pass_var = tk.BooleanVar(value=False)
        self.hint_var = tk.StringVar(
            value="Hỗ trợ: ip:port, ip:port:user:pass hoặc socks5://user:pass@ip:port"
        )

        self._build_ui(target_serials)
        self._bind_sync()
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        w = self.winfo_width()
        h = self.winfo_height()
        x = max(0, px + (pw - w) // 2)
        y = max(0, py + (ph - h) // 2)
        self.geometry(f"+{x}+{y}")

    def _build_ui(self, target_serials: list[str]) -> None:
        container = ttk.Frame(self, padding=16)
        container.pack(fill="both", expand=True)

        target_text = (
            f"Thiết bị: {target_serials[0]}"
            if len(target_serials) == 1
            else f"Áp dụng cho {len(target_serials)} thiết bị đã chọn"
        )
        ttk.Label(
            container,
            text=target_text,
            font=("Segoe UI", 10, "bold"),
            foreground="#1e3a8a",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        # Protocol selector
        ttk.Label(container, text="Giao thức:").grid(row=1, column=0, sticky="w", pady=4)
        self.proto_combo = ttk.Combobox(
            container,
            textvariable=self.protocol_var,
            values=list(SUPPORTED_PROTOCOLS),
            state="readonly",
            width=18,
        )
        self.proto_combo.grid(row=1, column=1, sticky="w", pady=4)
        self.proto_combo.bind("<<ComboboxSelected>>", self._on_protocol_changed)

        # Quick input section
        quick_frame = ttk.LabelFrame(
            container,
            text="Nhập nhanh (ip(host):port:username:password)",
            padding=10,
        )
        quick_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 8))
        quick_frame.columnconfigure(0, weight=1)

        quick_row = ttk.Frame(quick_frame)
        quick_row.grid(row=0, column=0, sticky="ew")
        quick_row.columnconfigure(0, weight=1)

        self.quick_entry = ttk.Entry(quick_row, textvariable=self.quick_var, width=44)
        self.quick_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(quick_row, text="Dán", width=7, command=self._paste_quick).grid(
            row=0, column=1, padx=(0, 4)
        )
        ttk.Button(quick_row, text="Xóa", width=7, command=self._clear_all).grid(
            row=0, column=2
        )

        self.hint_label = ttk.Label(
            quick_frame,
            textvariable=self.hint_var,
            foreground="#475569",
            font=("Segoe UI", 8),
        )
        self.hint_label.grid(row=1, column=0, sticky="w", pady=(4, 0))

        # Individual fields section
        fields_frame = ttk.LabelFrame(container, text="Thông tin từng mục", padding=10)
        fields_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        fields_frame.columnconfigure(1, weight=1)

        ttk.Label(fields_frame, text="Host / IP:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(fields_frame, textvariable=self.host_var, width=36).grid(
            row=0, column=1, columnspan=2, sticky="ew", pady=4, padx=(8, 0)
        )

        ttk.Label(fields_frame, text="Port:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(fields_frame, textvariable=self.port_var, width=16).grid(
            row=1, column=1, sticky="w", pady=4, padx=(8, 0)
        )

        ttk.Label(fields_frame, text="Username:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(fields_frame, textvariable=self.user_var, width=36).grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=4, padx=(8, 0)
        )

        ttk.Label(fields_frame, text="Password:").grid(row=3, column=0, sticky="w", pady=4)
        self.pass_entry = ttk.Entry(
            fields_frame,
            textvariable=self.pass_var,
            show="*",
            width=28,
        )
        self.pass_entry.grid(row=3, column=1, sticky="ew", pady=4, padx=(8, 4))
        ttk.Checkbutton(
            fields_frame,
            text="Hiện",
            variable=self.show_pass_var,
            command=self._toggle_password,
        ).grid(row=3, column=2, sticky="w", pady=4)

        # Options
        opts_frame = ttk.Frame(container)
        opts_frame.grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 10))
        self.udp_check = ttk.Checkbutton(
            opts_frame,
            text="Bật UDP (dành cho SOCKS5)",
            variable=self.udp_var,
        )
        self.udp_check.pack(anchor="w")
        ttk.Checkbutton(
            opts_frame,
            text="Tự động kiểm tra & chuẩn hóa settings.ini trước khi bật",
            variable=self.ensure_settings_var,
        ).pack(anchor="w")
        ttk.Checkbutton(
            opts_frame,
            text="Xác minh IP đầu ra sau khi bật Proxy",
            variable=self.verify_ip_var,
        ).pack(anchor="w")

        # Buttons
        btn_row = ttk.Frame(container)
        btn_row.grid(row=5, column=0, columnspan=3, sticky="e")
        ttk.Button(btn_row, text="Hủy", width=12, command=self.destroy).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(
            btn_row,
            text="Áp dụng & Bật Proxy",
            width=20,
            command=self._on_submit,
        ).pack(side="right")

        self.bind("<Return>", lambda _e: self._on_submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.quick_entry.focus_set()

    def _bind_sync(self) -> None:
        self.quick_var.trace_add("write", lambda *_: self._on_quick_changed())
        for var in (self.host_var, self.port_var, self.user_var, self.pass_var):
            var.trace_add("write", lambda *_: self._on_fields_changed())

    def _on_protocol_changed(self, _event: Any = None) -> None:
        proto = self.protocol_var.get().strip().lower()
        self.udp_var.set(proto == "socks5")

    def _toggle_password(self) -> None:
        self.pass_entry.configure(show="" if self.show_pass_var.get() else "*")

    def _paste_quick(self) -> None:
        try:
            clip = self.clipboard_get().strip()
        except tk.TclError:
            clip = ""
        if clip:
            first_line = clip.splitlines()[0].strip()
            self.quick_var.set(first_line)

    def _clear_all(self) -> None:
        self._syncing = True
        try:
            self.quick_var.set("")
            self.host_var.set("")
            self.port_var.set("")
            self.user_var.set("")
            self.pass_var.set("")
            self.hint_label.configure(foreground="#475569")
            self.hint_var.set("Hỗ trợ: ip:port, ip:port:user:pass hoặc socks5://user:pass@ip:port")
        finally:
            self._syncing = False

    def _on_quick_changed(self) -> None:
        if self._syncing:
            return
        raw = self.quick_var.get().strip()
        if not raw:
            self.hint_label.configure(foreground="#475569")
            self.hint_var.set("Hỗ trợ: ip:port, ip:port:user:pass hoặc socks5://user:pass@ip:port")
            return

        try:
            parsed = parse_proxy_string(raw, default_protocol=self.protocol_var.get())
        except ValueError as exc:
            self.hint_label.configure(foreground="#b91c1c")
            self.hint_var.set(str(exc))
            return

        self._syncing = True
        try:
            if "://" in raw:
                self.protocol_var.set(parsed.protocol)
                self.udp_var.set(parsed.protocol == "socks5")
            self.host_var.set(parsed.host)
            self.port_var.set(str(parsed.port))
            self.user_var.set(parsed.username)
            self.pass_var.set(parsed.password)
            self.hint_label.configure(foreground="#15803d")
            self.hint_var.set(f"Hợp lệ: {parsed.to_display_string()}")
        finally:
            self._syncing = False

    def _on_fields_changed(self) -> None:
        if self._syncing:
            return
        host = self.host_var.get().strip()
        port = self.port_var.get().strip()
        user = self.user_var.get().strip()
        pwd = self.pass_var.get()

        self._syncing = True
        try:
            if host and port:
                if user or pwd:
                    self.quick_var.set(f"{host}:{port}:{user}:{pwd}")
                else:
                    self.quick_var.set(f"{host}:{port}")
            elif not host and not port and not user and not pwd:
                self.quick_var.set("")
        finally:
            self._syncing = False

    def _on_submit(self) -> None:
        host = self.host_var.get().strip()
        port_raw = self.port_var.get().strip()
        if not host or not port_raw:
            quick = self.quick_var.get().strip()
            if quick:
                try:
                    proxy = parse_proxy_string(quick, default_protocol=self.protocol_var.get())
                except ValueError as exc:
                    messagebox.showerror("Dữ liệu không hợp lệ", str(exc), parent=self)
                    return
            else:
                messagebox.showerror(
                    "Thiếu thông tin",
                    "Vui lòng nhập Host/IP và Port hoặc dán chuỗi proxy vào ô nhập nhanh.",
                    parent=self,
                )
                return
        else:
            try:
                port = int(port_raw)
                if not (1 <= port <= 65535):
                    raise ValueError
            except ValueError:
                messagebox.showerror(
                    "Port không hợp lệ",
                    "Port phải là số nguyên từ 1 đến 65535.",
                    parent=self,
                )
                return

            proto = self.protocol_var.get().strip().lower()
            if proto not in SUPPORTED_PROTOCOLS:
                proto = "socks5"
            proxy = ProxyConfig(
                protocol=proto,
                host=host,
                port=port,
                username=self.user_var.get().strip(),
                password=self.pass_var.get(),
                udp=self.udp_var.get() if proto == "socks5" else False,
            )

        self.result = {
            "proxy": proxy,
            "ensure_settings": self.ensure_settings_var.get(),
            "verify_ip": self.verify_ip_var.get(),
        }
        self.destroy()


class InstallModuleDialog(tk.Toplevel):
    """Dialog to choose or download a box_for_magisk .zip module and install on devices."""

    def __init__(
        self,
        parent: tk.Misc,
        target_serials: list[str],
        last_zip: str = "",
        last_mihomo: str = "",
        log_cb: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Cài đặt Module Magisk (box_for_magisk)")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.result: dict[str, Any] | None = None
        self._log_cb = log_cb

        self.zip_var = tk.StringVar(value=last_zip)
        self.mihomo_var = tk.StringVar(value=last_mihomo)
        self.silent_var = tk.BooleanVar(value=True)
        self.install_mihomo_var = tk.BooleanVar(value=True)
        self.install_curl_var = tk.BooleanVar(value=True)
        self.ensure_settings_var = tk.BooleanVar(value=True)
        self.reboot_var = tk.BooleanVar(value=False)
        self.dl_status_var = tk.StringVar(value="")

        self._build_ui(target_serials)
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def _build_ui(self, target_serials: list[str]) -> None:
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=f"Cài đặt module Magisk lên {len(target_serials)} thiết bị đã chọn",
            font=("Segoe UI", 10, "bold"),
            foreground="#1e3a8a",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        ttk.Label(frame, text="Tệp Module (.zip):").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=self.zip_var, width=48).grid(
            row=1, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(frame, text="Chọn tệp...", command=self._browse_zip).grid(
            row=1, column=2, pady=4
        )

        dl_row = ttk.Frame(frame)
        dl_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 8))
        self.dl_btn = ttk.Button(
            dl_row,
            text="Tải box_for_magisk mới nhất từ GitHub",
            command=self._download_latest,
        )
        self.dl_btn.pack(side="left")
        ttk.Label(dl_row, textvariable=self.dl_status_var, foreground="#0f766e").pack(
            side="left", padx=(10, 0)
        )

        ttk.Checkbutton(
            frame,
            text="Cài đặt tự động (bỏ qua bước chờ nhấn nút Tăng/Giảm âm lượng)",
            variable=self.silent_var,
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, 2))

        ttk.Checkbutton(
            frame,
            text="Tự động cài nhân Mihomo từ cache PC (bắt buộc để chạy Proxy)",
            variable=self.install_mihomo_var,
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=2)

        ttk.Label(frame, text="Tệp Mihomo cục bộ (để trống = tự tải):").grid(
            row=5, column=0, sticky="w", pady=4
        )
        ttk.Entry(frame, textvariable=self.mihomo_var, width=48).grid(
            row=5, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(frame, text="Chọn...", command=self._browse_mihomo).grid(
            row=5, column=2, pady=4
        )

        ttk.Checkbutton(
            frame,
            text="Cài kèm curl tĩnh (khuyên dùng để kiểm tra IP HTTPS ổn định)",
            variable=self.install_curl_var,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=2)

        ttk.Checkbutton(
            frame,
            text="Tự động chuẩn hóa settings.ini về tproxy/mihomo sau khi cài",
            variable=self.ensure_settings_var,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=2)

        ttk.Checkbutton(
            frame,
            text="Tự động khởi động lại thiết bị sau khi cài đặt thành công",
            variable=self.reboot_var,
        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(2, 8))

        ttk.Label(
            frame,
            text=(
                "Chỉ cần nhân Mihomo là đủ chạy Proxy; tool tự bỏ qua yq/sing-box/xray/v2fly/hysteria "
                "và chỉ tải 1 lần cho mọi máy cùng CPU."
            ),
            foreground="#475569",
            font=("Segoe UI", 8),
            wraplength=600,
            justify="left",
        ).grid(row=9, column=0, columnspan=3, sticky="w", pady=(0, 4))

        ttk.Label(
            frame,
            text="Lưu ý: Sau khi cài module lần đầu hoặc nâng cấp, Magisk cần reboot để kích hoạt module.",
            foreground="#64748b",
            font=("Segoe UI", 8),
        ).grid(row=10, column=0, columnspan=3, sticky="w", pady=(0, 12))

        btns = ttk.Frame(frame)
        btns.grid(row=11, column=0, columnspan=3, sticky="e")
        ttk.Button(btns, text="Hủy", width=12, command=self.destroy).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(btns, text="Bắt đầu cài đặt", width=18, command=self._submit).pack(
            side="right"
        )

    def _browse_zip(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Chọn tệp Module Magisk (.zip)",
            filetypes=[("Magisk Module ZIP", "*.zip"), ("All files", "*.*")],
        )
        if path:
            self.zip_var.set(path)

    def _browse_mihomo(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="Chọn tệp binary Mihomo cục bộ",
            filetypes=[("Mihomo Binary", "*"), ("All files", "*.*")],
        )
        if path:
            self.mihomo_var.set(path)

    def _download_latest(self) -> None:
        self.dl_btn.configure(state="disabled")
        self.dl_status_var.set("Đang tải từ GitHub...")

        def worker() -> None:
            ok, res = AdbManager.download_latest_box_module(DOWNLOADS_DIR)
            if not self.winfo_exists():
                return
            self.after(0, lambda: self._on_download_done(ok, res))

        threading.Thread(target=worker, daemon=True).start()

    def _on_download_done(self, ok: bool, res: str) -> None:
        if not self.winfo_exists():
            return
        self.dl_btn.configure(state="normal")
        if ok:
            self.zip_var.set(res)
            self.dl_status_var.set(f"Đã tải: {Path(res).name}")
            if self._log_cb:
                self._log_cb(f"Đã tải module về: {res}")
        else:
            self.dl_status_var.set("")
            messagebox.showerror("Lỗi tải xuống", res, parent=self)

    def _submit(self) -> None:
        path = self.zip_var.get().strip()
        if not path or not Path(path).is_file():
            messagebox.showerror(
                "Thiếu tệp ZIP",
                "Vui lòng chọn tệp .zip hợp lệ hoặc tải từ GitHub.",
                parent=self,
            )
            return
        mihomo_path = self.mihomo_var.get().strip()
        if mihomo_path and not Path(mihomo_path).is_file():
            messagebox.showerror(
                "Tệp Mihomo không hợp lệ",
                f"Không tìm thấy tệp Mihomo cục bộ:\n{mihomo_path}",
                parent=self,
            )
            return
        self.result = {
            "zip_path": path,
            "silent_mode": self.silent_var.get(),
            "install_mihomo": self.install_mihomo_var.get(),
            "install_curl": self.install_curl_var.get(),
            "mihomo_path": mihomo_path,
            "ensure_settings": self.ensure_settings_var.get(),
            "reboot": self.reboot_var.get(),
        }
        self.destroy()


class SettingsCheckDialog(tk.Toplevel):
    """Displays settings.ini check details across devices and provides 1-click auto-fix."""

    def __init__(
        self,
        parent: tk.Misc,
        results: list[dict[str, Any]],
        on_fix_requested: Callable[[list[str]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Kiểm tra cấu hình /data/adb/box/settings.ini")
        self.geometry("840x430")
        self.transient(parent)
        self.grab_set()
        self._on_fix_requested = on_fix_requested
        self._results = results

        self._build_ui()
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def _build_ui(self) -> None:
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)

        expected_str = ", ".join(f'{k}="{v}"' for k, v in REQUIRED_SETTINGS_INI.items())
        ttk.Label(
            frame,
            text=f"Tham số chuẩn yêu cầu: {expected_str} (xuống dòng LF)",
            font=("Segoe UI", 9),
            foreground="#334155",
            wraplength=800,
        ).pack(anchor="w", pady=(0, 8))

        cols = ("serial", "status", "crlf", "details")
        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=12)
        self.tree.heading("serial", text="Serial")
        self.tree.heading("status", text="Kết quả")
        self.tree.heading("crlf", text="Định dạng dòng")
        self.tree.heading("details", text="Chi tiết tham số lệch / thiếu")

        self.tree.column("serial", width=155, anchor="w")
        self.tree.column("status", width=110, anchor="center")
        self.tree.column("crlf", width=110, anchor="center")
        self.tree.column("details", width=420, anchor="w")

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.tag_configure("ok", background="#e8f5e9", foreground="#1b5e20")
        self.tree.tag_configure("warn", background="#fff8e1", foreground="#b45309")
        self.tree.tag_configure("err", background="#ffebee", foreground="#b71c1c")

        fixable_serials: list[str] = []
        for entry in self._results:
            serial = entry["serial"]
            exists = entry["exists"]
            report = entry.get("report") or {}
            err_msg = entry.get("error")

            if err_msg:
                self.tree.insert(
                    "", "end", values=(serial, "Lỗi", "-", err_msg), tags=("err",)
                )
                continue
            if not exists:
                self.tree.insert(
                    "",
                    "end",
                    values=(serial, "Thiếu file", "-", "Không tìm thấy /data/adb/box/settings.ini"),
                    tags=("err",),
                )
                continue

            crlf_txt = "CRLF (Lỗi)" if report.get("has_crlf") else "LF (Chuẩn)"
            if report.get("all_ok"):
                self.tree.insert(
                    "",
                    "end",
                    values=(serial, "Đạt chuẩn", crlf_txt, "Tất cả 6 tham số đều chính xác."),
                    tags=("ok",),
                )
            else:
                fixable_serials.append(serial)
                diffs = []
                for k, item in (report.get("items") or {}).items():
                    if not item["ok"]:
                        actual_disp = item["actual"] if item["actual"] is not None else "<thiếu>"
                        diffs.append(f'{k}: "{actual_disp}" -> "{item["expected"]}"')
                if report.get("has_crlf"):
                    diffs.append("Chứa CRLF (\\r\\n)")
                self.tree.insert(
                    "",
                    "end",
                    values=(serial, "Cần sửa", crlf_txt, "; ".join(diffs)),
                    tags=("warn",),
                )

        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x", pady=(10, 0))
        fix_btn = ttk.Button(
            btn_row,
            text=f"Tự động sửa settings.ini về chuẩn ({len(fixable_serials)} máy)",
            command=lambda: self._trigger_fix(fixable_serials),
            state="normal" if fixable_serials else "disabled",
        )
        fix_btn.pack(side="left")
        ttk.Button(btn_row, text="Đóng", width=12, command=self.destroy).pack(side="right")

    def _trigger_fix(self, serials: list[str]) -> None:
        self.destroy()
        if serials:
            self._on_fix_requested(serials)


class PackageFilterDialog(tk.Toplevel):
    """Optional dialog to edit /data/adb/box/package.list.cfg (whitelist/blacklist)."""

    def __init__(
        self,
        parent: tk.Misc,
        target_serials: list[str],
        initial_mode: str = "blacklist",
        initial_packages: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("Lọc ứng dụng qua Proxy (package.list.cfg)")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.result: dict[str, Any] | None = None

        self.mode_var = tk.StringVar(value=initial_mode)
        self._build_ui(target_serials, initial_packages or [])
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def _build_ui(self, target_serials: list[str], initial_packages: list[str]) -> None:
        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=f"Áp dụng cho {len(target_serials)} thiết bị đã chọn",
            font=("Segoe UI", 10, "bold"),
            foreground="#1e3a8a",
        ).pack(anchor="w", pady=(0, 8))

        mode_row = ttk.Frame(frame)
        mode_row.pack(fill="x", pady=(0, 8))
        ttk.Label(mode_row, text="Chế độ lọc:").pack(side="left")
        ttk.Radiobutton(
            mode_row,
            text="blacklist (chặn app trong danh sách đi qua proxy)",
            variable=self.mode_var,
            value="blacklist",
        ).pack(side="left", padx=(10, 10))
        ttk.Radiobutton(
            mode_row,
            text="whitelist (chỉ app trong danh sách đi qua proxy)",
            variable=self.mode_var,
            value="whitelist",
        ).pack(side="left")

        ttk.Label(
            frame,
            text="Danh sách package name (mỗi dòng 1 package, ví dụ: com.android.chrome):",
        ).pack(anchor="w")

        self.text = scrolledtext.ScrolledText(frame, width=60, height=12, font=("Consolas", 9))
        self.text.pack(fill="both", expand=True, pady=(4, 10))
        if initial_packages:
            self.text.insert("1.0", "\n".join(initial_packages))

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="Hủy", width=12, command=self.destroy).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(btns, text="Lưu cấu hình lọc app", width=22, command=self._submit).pack(
            side="right"
        )

    def _submit(self) -> None:
        lines = [
            line.strip()
            for line in self.text.get("1.0", "end").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.result = {"mode": self.mode_var.get(), "packages": lines}
        self.destroy()


class ProxyManagerApp:
    """Main desktop application window for managing ADB devices and Mihomo proxies."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1260x740")
        self.root.minsize(1020, 600)

        self.state = StateStore()
        self.adb = AdbManager(adb_path=self.state.get_setting("adb_path", ""))

        self.devices: dict[str, DeviceInfo] = {}
        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy_count = 0

        self.workers_var = tk.IntVar(value=int(self.state.get_setting("max_workers", 8)))
        self.summary_var = tk.StringVar(value="Đang khởi tạo...")

        self._setup_style()
        self._build_layout()
        self.root.after(80, self._drain_queue)
        self.root.after(150, self.refresh_devices)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        available = style.theme_names()
        for candidate in ("vista", "xpnative", "clam"):
            if candidate in available:
                style.theme_use(candidate)
                break
        style.configure(".", font=("Segoe UI", 9))
        style.configure("Treeview", rowheight=26, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("Action.TButton", font=("Segoe UI", 9), padding=(8, 4))
        style.configure("Compact.TButton", font=("Segoe UI", 9), padding=(6, 3))

    def _build_layout(self) -> None:
        self.root.configure(bg="#f1f5f9")

        # Row 1: Primary controls + selection/threads
        self.toolbar1 = ttk.Frame(self.root, padding=(10, 8, 10, 3))
        self.toolbar1.pack(fill="x")

        ttk.Button(
            self.toolbar1,
            text="Tải lại danh sách",
            style="Action.TButton",
            command=self.refresh_devices,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar1,
            text="Cài đặt Module",
            style="Action.TButton",
            command=self.open_install_module_dialog,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar1,
            text="Kiểm tra settings.ini",
            style="Action.TButton",
            command=self.check_settings_action,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar1,
            text="Config Proxy",
            style="Action.TButton",
            command=self.open_config_proxy_dialog,
        ).pack(side="left", padx=(0, 5))

        self.stop_proxy_btn = ttk.Button(
            self.toolbar1,
            text="Tắt Proxy",
            style="Action.TButton",
            command=self.stop_proxy_action,
        )
        self.stop_proxy_btn.pack(side="left", padx=(0, 5))

        # Right side selection + threads
        right_ctrl = ttk.Frame(self.toolbar1)
        right_ctrl.pack(side="right")

        ttk.Button(
            right_ctrl,
            text="Chọn tất cả",
            style="Compact.TButton",
            command=self.select_all,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            right_ctrl,
            text="Bỏ chọn",
            style="Compact.TButton",
            command=self.clear_selection,
        ).pack(side="left", padx=(0, 8))
        ttk.Label(right_ctrl, text="Luồng:").pack(side="left")
        spin = ttk.Spinbox(
            right_ctrl,
            from_=1,
            to=20,
            width=4,
            textvariable=self.workers_var,
            command=self._save_workers,
        )
        spin.pack(side="left", padx=(4, 0))

        # Row 2: Secondary utility controls
        self.toolbar2 = ttk.Frame(self.root, padding=(10, 0, 10, 4))
        self.toolbar2.pack(fill="x")

        ttk.Button(
            self.toolbar2,
            text="Kiểm tra IP",
            style="Action.TButton",
            command=self.check_ip_action,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar2,
            text="Kiểm tra Proxy (PC)",
            style="Action.TButton",
            command=self.check_proxy_pc_action,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar2,
            text="Gán hàng loạt (TXT/CSV)",
            style="Action.TButton",
            command=self.batch_assign_from_file,
        ).pack(side="left", padx=(0, 5))

        ttk.Button(
            self.toolbar2,
            text="Lọc ứng dụng",
            style="Action.TButton",
            command=self.open_package_filter_dialog,
        ).pack(side="left", padx=(0, 5))

        # Device table
        table_container = ttk.Frame(self.root, padding=(10, 4, 10, 4))
        table_container.pack(fill="both", expand=True)

        columns = (
            "serial",
            "model",
            "root",
            "module",
            "settings",
            "service",
            "proxy",
            "ip",
            "status",
        )
        self.tree = ttk.Treeview(
            table_container,
            columns=columns,
            show="headings",
            selectmode="extended",
        )

        headings = {
            "serial": ("Serial", 145, "w"),
            "model": ("Tên máy", 125, "w"),
            "root": ("Root", 115, "center"),
            "module": ("Module / Core", 115, "center"),
            "settings": ("settings.ini", 95, "center"),
            "service": ("Dịch vụ", 95, "center"),
            "proxy": ("Proxy đang gán", 210, "w"),
            "ip": ("IP thực tế", 125, "center"),
            "status": ("Trạng thái", 220, "w"),
        }
        for col, (label, width, anchor) in headings.items():
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor=anchor)

        vsb = ttk.Scrollbar(table_container, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_container, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        table_container.rowconfigure(0, weight=1)
        table_container.columnconfigure(0, weight=1)

        self.tree.tag_configure("running", background="#e8f5e9", foreground="#1b5e20")
        self.tree.tag_configure("ready", background="#ffffff", foreground="#0f172a")
        self.tree.tag_configure("warn", background="#fff8e1", foreground="#b45309")
        self.tree.tag_configure("error", background="#ffebee", foreground="#b71c1c")
        self.tree.tag_configure("offline", background="#f1f5f9", foreground="#64748b")

        self.tree.bind("<Double-1>", lambda _e: self.open_config_proxy_dialog())
        self.tree.bind("<Button-3>", self._show_context_menu)

        # Context menu
        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_command(label="Config Proxy...", command=self.open_config_proxy_dialog)
        self.ctx_menu.add_command(label="Bật lại Proxy đã lưu", command=self.restart_saved_proxy_action)
        self.ctx_menu.add_command(label="Tắt Proxy", command=self.stop_proxy_action)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Kiểm tra settings.ini", command=self.check_settings_action)
        self.ctx_menu.add_command(label="Kiểm tra IP thực tế", command=self.check_ip_action)
        self.ctx_menu.add_command(label="Kiểm tra Proxy sống/chết từ PC", command=self.check_proxy_pc_action)
        self.ctx_menu.add_command(label="Cài đặt Module Magisk...", command=self.open_install_module_dialog)
        self.ctx_menu.add_command(label="Lọc ứng dụng...", command=self.open_package_filter_dialog)

        # Log console
        log_frame = ttk.LabelFrame(self.root, text="Nhật ký hoạt động", padding=(8, 4))
        log_frame.pack(fill="x", padx=10, pady=(2, 6))

        log_top = ttk.Frame(log_frame)
        log_top.pack(fill="x")
        ttk.Button(log_top, text="Xóa log", command=self._clear_log).pack(side="right")

        self.log_text = scrolledtext.ScrolledText(
            log_frame,
            height=9,
            font=("Consolas", 9),
            state="disabled",
            wrap="word",
        )
        self.log_text.pack(fill="both", expand=True, pady=(2, 0))

        # Status bar
        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill="x")
        ttk.Label(status_bar, textvariable=self.summary_var, foreground="#334155").pack(
            side="left"
        )

    def _show_context_menu(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.ctx_menu.tk_popup(event.x_root, event.y_root)

    def _save_workers(self) -> None:
        try:
            val = max(1, min(20, int(self.workers_var.get())))
        except (tk.TclError, ValueError):
            val = 8
            self.workers_var.set(val)
        self.state.set_setting("max_workers", val)

    def log(self, message: str) -> None:
        """Append a timestamped log line safely from UI thread or via queue."""
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {message}\n"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def log_async(self, message: str) -> None:
        """Thread-safe log submission from background workers."""
        self.ui_queue.put(("log", message))

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "devices_skeleton":
                    self._apply_device_skeleton(payload)
                elif kind == "device_update":
                    self._upsert_device_row(payload)
                elif kind == "busy":
                    self.busy_count = max(0, self.busy_count + payload)
                    self._update_summary()
                elif kind == "settings_dialog":
                    SettingsCheckDialog(self.root, payload, self._fix_settings_serials)
                elif kind == "pkg_dialog":
                    self._open_pkg_dialog_with_data(*payload)
                elif kind == "error_box":
                    title, msg = payload
                    messagebox.showerror(title, msg, parent=self.root)
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(80, self._drain_queue)

    def _get_max_workers(self) -> int:
        try:
            return max(1, min(20, int(self.workers_var.get())))
        except (tk.TclError, ValueError):
            return 8

    def _apply_device_skeleton(self, devices: list[DeviceInfo]) -> None:
        selected = set(self.tree.selection())
        self.devices = {d.serial: d for d in devices}
        for item in self.tree.get_children():
            self.tree.delete(item)
        for dev in devices:
            saved = self.state.get_device_proxy(dev.serial)
            if saved:
                dev.active_proxy = saved
            self._upsert_device_row(dev)
            if dev.serial in selected and self.tree.exists(dev.serial):
                self.tree.selection_add(dev.serial)
        self._update_summary()

    def _upsert_device_row(self, dev: DeviceInfo) -> None:
        self.devices[dev.serial] = dev
        if dev.active_proxy is None:
            saved = self.state.get_device_proxy(dev.serial)
            if saved:
                dev.active_proxy = saved

        if dev.adb_state != "device":
            root_col = "-"
            mod_col = "-"
            set_col = "-"
            svc_col = "-"
            tag = "offline"
        else:
            root_col = dev.root_info if dev.root_ok else (dev.root_info or "Chưa Root")
            if dev.module_installed and dev.mihomo_exists:
                mod_col = "Sẵn sàng"
            elif dev.module_installed:
                mod_col = "Thiếu mihomo"
            else:
                mod_col = "Chưa cài"

            if dev.settings_ok is True:
                set_col = "Chuẩn"
            elif dev.settings_ok is False:
                set_col = "Cần sửa"
            else:
                set_col = "-"

            svc_col = "Đang chạy" if dev.service_running else "Đã tắt"

            if not dev.root_ok or not dev.module_installed or not dev.mihomo_exists:
                tag = "error"
            elif dev.settings_ok is False:
                tag = "warn"
            elif dev.service_running:
                tag = "running"
            else:
                tag = "ready"

        proxy_col = dev.active_proxy.to_display_string() if dev.active_proxy else "-"
        ip_col = dev.external_ip or "-"
        values = (
            dev.serial,
            dev.model or "-",
            root_col,
            mod_col,
            set_col,
            svc_col,
            proxy_col,
            ip_col,
            dev.status_text or "-",
        )

        if self.tree.exists(dev.serial):
            self.tree.item(dev.serial, values=values, tags=(tag,))
        else:
            self.tree.insert("", "end", iid=dev.serial, values=values, tags=(tag,))
        self._update_summary()

    def _update_summary(self) -> None:
        total = len(self.devices)
        online = sum(1 for d in self.devices.values() if d.adb_state == "device")
        rooted = sum(1 for d in self.devices.values() if d.root_ok)
        running = sum(1 for d in self.devices.values() if d.service_running)
        busy_txt = "Đang xử lý tác vụ..." if self.busy_count > 0 else "Sẵn sàng"
        self.summary_var.set(
            f"Tổng thiết bị: {total} | Online: {online} | Đã Root: {rooted} | Đang chạy Proxy: {running} | {busy_txt}"
        )

    def select_all(self) -> None:
        items = self.tree.get_children()
        if items:
            self.tree.selection_set(items)

    def clear_selection(self) -> None:
        self.tree.selection_remove(self.tree.selection())

    def _get_target_serials(self, require_selection: bool = False) -> list[str]:
        selected = list(self.tree.selection())
        if selected:
            return selected
        if require_selection:
            return []
        online = [s for s, d in self.devices.items() if d.adb_state == "device"]
        return online

    # --- Actions ---

    def refresh_devices(self) -> None:
        """Reload connected ADB devices and inspect root/module/settings/proxy state in parallel."""
        self.log("Đang quét danh sách thiết bị ADB...")
        self.ui_queue.put(("busy", 1))

        def worker() -> None:
            try:
                base_list = self.adb.list_devices()
                self.ui_queue.put(("devices_skeleton", base_list))
                self.log_async(f"Phát hiện {len(base_list)} thiết bị ADB.")

                online_devs = [d for d in base_list if d.adb_state == "device"]
                if online_devs:
                    with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                        futures = {
                            pool.submit(self.adb.inspect_device, d.serial, d): d.serial
                            for d in online_devs
                        }
                        for fut in as_completed(futures):
                            serial = futures[fut]
                            try:
                                updated = fut.result()
                                if updated.active_proxy is not None:
                                    self.state.set_device_proxy(serial, updated.active_proxy)
                                self.ui_queue.put(("device_update", updated))
                            except Exception as exc:
                                self.log_async(f"[{serial}] Lỗi kiểm tra thiết bị: {exc}")
            except Exception as exc:
                self.log_async(f"Lỗi quét ADB: {exc}")
                self.ui_queue.put(("error_box", ("Lỗi ADB", str(exc))))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=worker, daemon=True).start()

    def open_install_module_dialog(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để cài đặt module.",
                parent=self.root,
            )
            return

        dlg = InstallModuleDialog(
            self.root,
            serials,
            last_zip=self.state.get_setting("last_module_zip", ""),
            last_mihomo=self.state.get_setting("last_mihomo_bin", ""),
            log_cb=self.log,
        )
        self.root.wait_window(dlg)
        if not dlg.result:
            return

        zip_path = dlg.result["zip_path"]
        silent_mode = dlg.result["silent_mode"]
        install_mihomo = dlg.result["install_mihomo"]
        install_curl = dlg.result["install_curl"]
        mihomo_path = dlg.result["mihomo_path"]
        ensure_settings = dlg.result["ensure_settings"]
        reboot = dlg.result["reboot"]
        self.state.set_setting("last_module_zip", zip_path)
        self.state.set_setting("last_mihomo_bin", mihomo_path)
        self.log(f"Bắt đầu cài module {Path(zip_path).name} cho {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def run_one(serial: str) -> None:
            dev = self.devices.get(serial, DeviceInfo(serial=serial, adb_state="device"))
            dev.status_text = "Đang cài module..."
            self.ui_queue.put(("device_update", dev))

            ok, msg = self.adb.install_magisk_module(
                serial,
                zip_path,
                reboot=reboot,
                log_cb=self.log_async,
                silent_mode=silent_mode,
                install_mihomo=install_mihomo,
                install_curl=install_curl,
                mihomo_local_path=mihomo_path,
                ensure_settings=ensure_settings,
                kernel_cache_dir=DOWNLOADS_DIR / "kernels",
            )
            self.log_async(f"[{serial}] {msg}")
            if ok and not reboot:
                refreshed = self.adb.inspect_device(serial, dev)
                refreshed.status_text = msg
                self.ui_queue.put(("device_update", refreshed))
            else:
                dev.status_text = msg
                self.ui_queue.put(("device_update", dev))

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(run_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def check_settings_action(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để kiểm tra settings.ini.",
                parent=self.root,
            )
            return

        self.log(f"Đang kiểm tra settings.ini trên {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def check_one(serial: str) -> dict[str, Any]:
            try:
                exists, report, _ = self.adb.check_settings_ini(serial)
                dev = self.devices.get(serial)
                if dev:
                    dev.settings_report = report
                    dev.settings_ok = bool(report["all_ok"]) if exists else False
                    self.ui_queue.put(("device_update", dev))
                return {"serial": serial, "exists": exists, "report": report, "error": None}
            except Exception as exc:
                return {"serial": serial, "exists": False, "report": None, "error": str(exc)}

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    results = list(pool.map(check_one, serials))
                self.ui_queue.put(("settings_dialog", results))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def _fix_settings_serials(self, serials: list[str]) -> None:
        self.log(f"Đang chuẩn hóa settings.ini cho {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def fix_one(serial: str) -> None:
            try:
                ok, msg, report = self.adb.fix_settings_ini(serial)
                self.log_async(f"[{serial}] {msg}")
                dev = self.devices.get(serial)
                if dev:
                    dev.settings_report = report
                    dev.settings_ok = ok
                    dev.status_text = msg
                    self.ui_queue.put(("device_update", dev))
            except Exception as exc:
                self.log_async(f"[{serial}] Lỗi sửa settings.ini: {exc}")

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(fix_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def stop_proxy_action(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để tắt dịch vụ Proxy.",
                parent=self.root,
            )
            return

        self.log(f"Đang tắt dịch vụ Proxy trên {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def stop_one(serial: str) -> None:
            dev = self.devices.get(serial, DeviceInfo(serial=serial, adb_state="device"))
            dev.status_text = "Đang tắt Proxy..."
            self.ui_queue.put(("device_update", dev))
            try:
                ok, msg = self.adb.stop_proxy(serial)
                self.log_async(f"[{serial}] {msg}")
                dev.service_running = not ok
                dev.external_ip = "" if ok else dev.external_ip
                dev.status_text = "Đã tắt Proxy" if ok else msg
            except Exception as exc:
                self.log_async(f"[{serial}] Lỗi tắt Proxy: {exc}")
                dev.status_text = f"Lỗi: {exc}"
            self.ui_queue.put(("device_update", dev))

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(stop_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def open_config_proxy_dialog(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để cấu hình Proxy.",
                parent=self.root,
            )
            return

        initial_proxy: ProxyConfig | None = None
        if len(serials) == 1:
            dev = self.devices.get(serials[0])
            if dev and dev.active_proxy:
                initial_proxy = dev.active_proxy
            else:
                initial_proxy = self.state.get_device_proxy(serials[0])

        dlg = ProxyConfigDialog(self.root, serials, initial_proxy=initial_proxy)
        self.root.wait_window(dlg)
        if not dlg.result:
            return

        proxy: ProxyConfig = dlg.result["proxy"]
        ensure_settings: bool = dlg.result["ensure_settings"]
        verify_ip: bool = dlg.result["verify_ip"]

        assignments = [(serial, proxy) for serial in serials]
        self._apply_proxy_assignments(assignments, ensure_settings=ensure_settings, verify_ip=verify_ip)

    def restart_saved_proxy_action(self) -> None:
        serials = self._get_target_serials()
        assignments: list[tuple[str, ProxyConfig]] = []
        missing: list[str] = []
        for s in serials:
            dev = self.devices.get(s)
            proxy = (dev.active_proxy if dev else None) or self.state.get_device_proxy(s)
            if proxy:
                assignments.append((s, proxy))
            else:
                missing.append(s)

        if missing:
            self.log(f"Bỏ qua {len(missing)} máy chưa có cấu hình proxy đã lưu: {', '.join(missing)}")
        if not assignments:
            messagebox.showwarning(
                "Chưa có Proxy",
                "Các thiết bị được chọn chưa có proxy nào được cấu hình trước đó.",
                parent=self.root,
            )
            return
        self._apply_proxy_assignments(assignments, ensure_settings=True, verify_ip=True)

    def batch_assign_from_file(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để gán proxy hàng loạt.",
                parent=self.root,
            )
            return

        path = filedialog.askopenfilename(
            parent=self.root,
            title="Chọn danh sách Proxy (.txt hoặc .csv)",
            filetypes=[("Proxy List", "*.txt *.csv"), ("All files", "*.*")],
        )
        if not path:
            return

        try:
            proxies = parse_proxy_file(path, default_protocol="socks5")
        except Exception as exc:
            messagebox.showerror("Lỗi đọc danh sách Proxy", str(exc), parent=self.root)
            return

        if not proxies:
            messagebox.showwarning("Danh sách trống", "Không tìm thấy proxy hợp lệ trong tệp.", parent=self.root)
            return

        count = min(len(serials), len(proxies))
        if len(proxies) < len(serials):
            proceed = messagebox.askyesno(
                "Số lượng Proxy ít hơn số máy",
                f"Có {len(serials)} thiết bị nhưng tệp chỉ có {len(proxies)} proxy.\n"
                f"Bạn có muốn gán 1-1 cho {count} thiết bị đầu tiên không?",
                parent=self.root,
            )
            if not proceed:
                return

        assignments = list(zip(serials[:count], proxies[:count]))
        self._apply_proxy_assignments(assignments, ensure_settings=True, verify_ip=True)

    def _apply_proxy_assignments(
        self,
        assignments: list[tuple[str, ProxyConfig]],
        ensure_settings: bool,
        verify_ip: bool,
    ) -> None:
        self.log(f"Bắt đầu cấu hình & bật Proxy cho {len(assignments)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def apply_one(pair: tuple[str, ProxyConfig]) -> None:
            serial, proxy = pair
            self.state.set_device_proxy(serial, proxy)

            dev = self.devices.get(serial, DeviceInfo(serial=serial, adb_state="device"))
            dev.active_proxy = proxy
            dev.external_ip = ""
            dev.status_text = "Đang áp dụng cấu hình Proxy..."
            self.ui_queue.put(("device_update", dev))

            try:
                res = self.adb.apply_proxy(
                    serial,
                    proxy,
                    ensure_settings=ensure_settings,
                    verify_ip=verify_ip,
                    log_cb=self.log_async,
                )
                dev.service_running = bool(res.get("running", False))
                if res.get("settings_ok") is not None:
                    dev.settings_ok = res["settings_ok"]
                dev.external_ip = res.get("ip", "")
                dev.status_text = res.get("message", "")
                self.log_async(f"[{serial}] {dev.status_text}")
            except Exception as exc:
                dev.status_text = f"Lỗi: {exc}"
                self.log_async(f"[{serial}] Lỗi áp dụng proxy: {exc}")

            self.ui_queue.put(("device_update", dev))

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(apply_one, assignments))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def check_ip_action(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để kiểm tra IP.",
                parent=self.root,
            )
            return

        self.log(f"Đang kiểm tra IP đầu ra trên {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def check_one(serial: str) -> None:
            dev = self.devices.get(serial, DeviceInfo(serial=serial, adb_state="device"))
            dev.status_text = "Đang kiểm tra IP..."
            self.ui_queue.put(("device_update", dev))
            ok, val = self.adb.check_external_ip(serial)
            if ok:
                dev.external_ip = val
                dev.status_text = f"IP hiện tại: {val}"
                self.log_async(f"[{serial}] IP đầu ra: {val}")
            else:
                dev.status_text = f"Lỗi kiểm tra IP: {val}"
                self.log_async(f"[{serial}] {dev.status_text}")
            self.ui_queue.put(("device_update", dev))

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(check_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def check_proxy_pc_action(self) -> None:
        """Test TCP reachability of assigned proxies directly from the Windows PC."""
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để kiểm tra Proxy.",
                parent=self.root,
            )
            return

        self.log(f"Đang kiểm tra kết nối TCP tới Proxy từ PC cho {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def check_one(serial: str) -> None:
            dev = self.devices.get(serial, DeviceInfo(serial=serial, adb_state="device"))
            proxy = dev.active_proxy or self.state.get_device_proxy(serial)
            if not proxy:
                dev.status_text = "Chưa gán Proxy"
                self.ui_queue.put(("device_update", dev))
                return
            ok, msg = self.adb.check_proxy_tcp(proxy, timeout=3.5)
            if ok:
                dev.status_text = f"Proxy sống ({proxy.host}:{proxy.port})"
                self.log_async(f"[{serial}] Proxy sống: {proxy.to_display_string()}")
            else:
                dev.status_text = f"Proxy chết/timeout ({proxy.host}:{proxy.port}): {msg}"
                self.log_async(f"[{serial}] {dev.status_text}")
            self.ui_queue.put(("device_update", dev))

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=max(1, min(20, len(serials)))) as pool:
                    list(pool.map(check_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()

    def open_package_filter_dialog(self) -> None:
        serials = self._get_target_serials()
        if not serials:
            messagebox.showwarning(
                "Chưa có thiết bị",
                "Không có thiết bị ADB online nào để cấu hình lọc ứng dụng.",
                parent=self.root,
            )
            return

        self.ui_queue.put(("busy", 1))

        def load_first() -> None:
            mode, packages = "blacklist", []
            try:
                mode, packages = self.adb.read_package_list(serials[0])
            except Exception as exc:
                self.log_async(f"[{serials[0]}] Không đọc được package.list.cfg: {exc}")
            finally:
                self.ui_queue.put(("busy", -1))
                self.ui_queue.put(("pkg_dialog", (serials, mode, packages)))

        threading.Thread(target=load_first, daemon=True).start()

    def _open_pkg_dialog_with_data(
        self,
        serials: list[str],
        mode: str,
        packages: list[str],
    ) -> None:
        dlg = PackageFilterDialog(
            self.root,
            serials,
            initial_mode=mode,
            initial_packages=packages,
        )
        self.root.wait_window(dlg)
        if not dlg.result:
            return

        new_mode = dlg.result["mode"]
        new_pkgs = dlg.result["packages"]
        self.log(f"Đang cập nhật package.list.cfg ({new_mode}) cho {len(serials)} thiết bị...")
        self.ui_queue.put(("busy", 1))

        def write_one(serial: str) -> None:
            try:
                self.adb.write_package_list(serial, new_mode, new_pkgs)
                self.log_async(
                    f"[{serial}] Đã lưu package.list.cfg ({new_mode}, {len(new_pkgs)} package)."
                )
            except Exception as exc:
                self.log_async(f"[{serial}] Lỗi lưu package.list.cfg: {exc}")

        def batch() -> None:
            try:
                with ThreadPoolExecutor(max_workers=self._get_max_workers()) as pool:
                    list(pool.map(write_one, serials))
            finally:
                self.ui_queue.put(("busy", -1))

        threading.Thread(target=batch, daemon=True).start()


def run_app() -> None:
    """Launch the ADB Proxy Manager desktop application."""
    root = tk.Tk()
    ProxyManagerApp(root)
    root.mainloop()


if __name__ == "__main__":
    run_app()
