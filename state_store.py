"""Thread-safe local JSON state persistence for device-to-proxy mappings and app settings."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from proxy_parser import ProxyConfig

DEFAULT_STATE_PATH = Path(__file__).resolve().parent / "data" / "state.json"


class StateStore:
    """Persists device proxy mappings and tool preferences on disk."""

    def __init__(self, path: Path | str = DEFAULT_STATE_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {
            "device_proxies": {},
            "last_module_zip": "",
            "last_mihomo_bin": "",
            "max_workers": 8,
            "adb_path": "",
        }
        self.load()

    def load(self) -> None:
        """Load state from JSON file if present; tolerate corrupt files gracefully."""
        with self._lock:
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(raw, dict):
                return
            if isinstance(raw.get("device_proxies"), dict):
                self._data["device_proxies"] = dict(raw["device_proxies"])
            if isinstance(raw.get("last_module_zip"), str):
                self._data["last_module_zip"] = raw["last_module_zip"]
            if isinstance(raw.get("last_mihomo_bin"), str):
                self._data["last_mihomo_bin"] = raw["last_mihomo_bin"]
            if isinstance(raw.get("max_workers"), int) and 1 <= raw["max_workers"] <= 32:
                self._data["max_workers"] = raw["max_workers"]
            if isinstance(raw.get("adb_path"), str):
                self._data["adb_path"] = raw["adb_path"]

    def save(self) -> None:
        """Write state atomically to disk."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_path.replace(self.path)

    def get_device_proxy(self, serial: str) -> ProxyConfig | None:
        """Return saved ProxyConfig for a device serial, or None."""
        with self._lock:
            entry = self._data["device_proxies"].get(serial)
            if not isinstance(entry, dict):
                return None
            try:
                proxy = ProxyConfig.from_dict(entry)
                return proxy if proxy.host and proxy.port else None
            except (TypeError, ValueError):
                return None

    def set_device_proxy(self, serial: str, proxy: ProxyConfig) -> None:
        """Save ProxyConfig for a device serial and persist."""
        with self._lock:
            self._data["device_proxies"][serial] = proxy.to_dict()
            self.save()

    def remove_device_proxy(self, serial: str) -> None:
        """Remove saved ProxyConfig for a device serial."""
        with self._lock:
            if serial in self._data["device_proxies"]:
                del self._data["device_proxies"][serial]
                self.save()

    def get_setting(self, key: str, default: Any = None) -> Any:
        """Get a top-level setting value."""
        with self._lock:
            return self._data.get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        """Set a top-level setting value and persist."""
        with self._lock:
            self._data[key] = value
            self.save()
