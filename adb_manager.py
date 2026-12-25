"""Windows-safe ADB and box_for_magisk (Mihomo) control layer."""

from __future__ import annotations

import gzip
import io
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from config_generator import (
    generate_clash_config,
    generate_package_list_cfg,
    inspect_settings_ini,
    parse_clash_config_proxy,
    parse_package_list_cfg,
    patch_settings_ini,
)
from proxy_parser import ProxyConfig

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

BENIGN_STOP_ERROR = "Failed to check BOX user group"
BOX_DIR = "/data/adb/box"
SETTINGS_INI_PATH = f"{BOX_DIR}/settings.ini"
CLASH_CONFIG_PATH = f"{BOX_DIR}/clash/config.yaml"
PACKAGE_LIST_PATH = f"{BOX_DIR}/package.list.cfg"
MIHOMO_BIN_PATH = f"{BOX_DIR}/bin/xclash/mihomo"
BOX_SERVICE_SCRIPT = f"{BOX_DIR}/scripts/box.service"
BOX_IPTABLES_SCRIPT = f"{BOX_DIR}/scripts/box.iptables"
BOX_TOOL_SCRIPT = f"{BOX_DIR}/scripts/box.tool"
DEFAULT_KERNEL_CACHE_DIR = Path(__file__).resolve().parent / "downloads" / "kernels"

_BINARY_DOWNLOAD_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

_MIHOMO_ARCH_MAP: dict[str, tuple[str, str]] = {
    "arm64": ("android", "arm64-v8"),
    "armv7": ("linux", "armv7"),
    "x86_64": ("linux", "amd64"),
    "x86": ("linux", "386"),
}

_CURL_ARCH_MAP: dict[str, str] = {
    "arm64": "aarch64",
    "armv7": "armv7",
    "x86_64": "amd64",
    "x86": "i686",
}


def _get_download_lock(tool: str, arch: str) -> threading.Lock:
    """Return a per-(tool, arch) lock to deduplicate concurrent binary downloads."""
    key = (tool, arch)
    with _LOCKS_GUARD:
        lock = _BINARY_DOWNLOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BINARY_DOWNLOAD_LOCKS[key] = lock
        return lock


def normalize_android_arch(raw_abi: str) -> str:
    """Normalize Android ABI / uname -m string to canonical arch key."""
    val = (raw_abi or "").strip().lower()
    if val in ("arm64-v8a", "aarch64", "arm64"):
        return "arm64"
    if val in ("armeabi-v7a", "armeabi", "armv7l", "armv8l", "armv7"):
        return "armv7"
    if val in ("x86_64", "amd64"):
        return "x86_64"
    if val in ("x86", "i686", "i386"):
        return "x86"
    raise ValueError(f"Kiến trúc CPU không được hỗ trợ: '{raw_abi}'")


def _resolve_github_latest_tag(repo: str) -> str:
    """Resolve latest GitHub release tag via redirect first, then API fallback."""
    headers = {"User-Agent": "proxy-tool"}
    try:
        resp = requests.get(
            f"https://github.com/{repo}/releases/latest",
            headers=headers,
            allow_redirects=True,
            timeout=15,
        )
        match = re.search(r"/releases/tag/([^/?#]+)", resp.url or "")
        if match:
            return match.group(1)
    except Exception:
        pass

    api_resp = requests.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={**headers, "Accept": "application/vnd.github+json"},
        timeout=15,
    )
    api_resp.raise_for_status()
    tag = str(api_resp.json().get("tag_name") or "").strip()
    if not tag:
        raise RuntimeError(f"Không lấy được phiên bản mới nhất của {repo}.")
    return tag


def prepare_silent_module_zip(source_zip_path: str | Path) -> tuple[Path, bool]:
    """Create a temporary zip with customize.sh patched to skip interactive getevent prompts."""
    src = Path(source_zip_path)
    with zipfile.ZipFile(src, "r") as zin:
        if "customize.sh" not in zin.namelist():
            return src, False
        raw_customize = zin.read("customize.sh").decode("utf-8", errors="replace")
        if "getevent" not in raw_customize:
            return src, False

        normalized = raw_customize.replace("\r\n", "\n").replace("\r", "\n")
        patched_lines: list[str] = []
        mirror_disabled = False
        for line in normalized.split("\n"):
            if re.match(r"^\s*apply_mirror\s*$", line):
                patched_lines.append("# [proxy-tool] skipped interactive apply_mirror")
                if not mirror_disabled:
                    patched_lines.append(
                        'sed -i \'s/use_ghproxy=.*/use_ghproxy="false"/\' /data/adb/box/scripts/box.tool 2>/dev/null || true'
                    )
                    mirror_disabled = True
            elif re.match(r"^\s*find_bin\s*$", line):
                patched_lines.append("# [proxy-tool] skipped interactive find_bin")
            elif re.match(r"^\s*apply_ini\s*$", line):
                patched_lines.append("# [proxy-tool] skipped interactive apply_ini")
            elif re.match(r"^\s*timeout\b.*\bgetevent\b.*$", line):
                patched_lines.append(f"# [proxy-tool] {line.lstrip()}")
            else:
                patched_lines.append(line)

        patched_bytes = ("\n".join(patched_lines)).encode("utf-8")

        fd, tmp_name = tempfile.mkstemp(prefix="box_silent_", suffix=".zip")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w") as zout:
                for item in zin.infolist():
                    info_copy = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                    info_copy.compress_type = item.compress_type
                    info_copy.external_attr = item.external_attr
                    info_copy.create_system = item.create_system
                    if item.filename == "customize.sh":
                        zout.writestr(info_copy, patched_bytes)
                    else:
                        zout.writestr(info_copy, zin.read(item.filename))
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        return tmp_path, True


@dataclass
class DeviceInfo:
    """Snapshot of an ADB-connected Android device and its proxy state."""

    serial: str
    adb_state: str = "unknown"
    model: str = ""
    root_ok: bool = False
    root_info: str = ""
    module_installed: bool = False
    mihomo_exists: bool = False
    settings_ok: bool | None = None
    settings_report: dict[str, Any] | None = None
    service_running: bool = False
    has_network: bool = True
    active_proxy: ProxyConfig | None = None
    external_ip: str = ""
    status_text: str = ""


def parse_adb_devices_output(output: str) -> list[DeviceInfo]:
    """Parse `adb devices -l` output into DeviceInfo objects."""
    devices: list[DeviceInfo] = []
    for raw_line in (output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("List of devices attached"):
            continue
        if line.startswith("*"):
            continue

        parts = line.split()
        if len(parts) < 2:
            continue

        serial = parts[0]
        adb_state = parts[1]
        model = ""
        for token in parts[2:]:
            if token.startswith("model:"):
                model = token.split(":", 1)[1].replace("_", " ").strip()
                break
        if not model:
            for token in parts[2:]:
                if token.startswith("device:"):
                    model = token.split(":", 1)[1].strip()
                    break

        status_text = "Đang kiểm tra..."
        if adb_state == "offline":
            status_text = "Offline"
        elif adb_state == "unauthorized":
            status_text = "Chưa cấp quyền USB Debugging"
        elif adb_state != "device":
            status_text = f"ADB: {adb_state}"

        devices.append(
            DeviceInfo(
                serial=serial,
                adb_state=adb_state,
                model=model,
                status_text=status_text,
            )
        )
    return devices


def _is_ip_literal(value: str) -> bool:
    """Return True if value is a valid IPv4/IPv6 address literal."""
    try:
        ipaddress.ip_address((value or "").strip())
        return True
    except ValueError:
        return False


class AdbManager:
    """Manages ADB commands, root scripts, Magisk modules, and Mihomo proxy lifecycle."""

    def __init__(self, adb_path: str = "") -> None:
        self.adb_path = adb_path.strip() if adb_path else ""

    def resolve_adb(self) -> str:
        """Locate adb executable path on Windows."""
        if self.adb_path and Path(self.adb_path).is_file():
            return self.adb_path
        found = shutil.which("adb")
        if found:
            return found
        candidates = [
            r"C:\platform-tools\adb.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        ]
        for candidate in candidates:
            if Path(candidate).is_file():
                return candidate
        raise FileNotFoundError(
            "Không tìm thấy adb.exe. Vui lòng cài Android Platform Tools hoặc thêm adb vào PATH."
        )

    def _run_adb(
        self,
        args: list[str],
        input_bytes: bytes | None = None,
        timeout: int = 20,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run an adb command safely as an argument list (never shell=True)."""
        adb_exe = self.resolve_adb()
        cmd = [adb_exe, *args]
        return subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )

    def run_shell(
        self,
        serial: str,
        command: str,
        timeout: int = 20,
    ) -> tuple[int, str, str]:
        """Execute a non-root shell command on a device."""
        proc = self._run_adb(["-s", serial, "shell", command], timeout=timeout)
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        return proc.returncode, stdout, stderr

    def run_root_script(
        self,
        serial: str,
        script: str,
        timeout: int = 30,
    ) -> tuple[int, str, str]:
        """Execute a multi-line script as root via stdin of `adb -s <serial> shell su`."""
        clean_script = script.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        payload = f"{clean_script}\nexit $?\n".encode("utf-8")
        proc = self._run_adb(
            ["-s", serial, "shell", "su"],
            input_bytes=payload,
            timeout=timeout,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        return proc.returncode, stdout, stderr

    def list_devices(self) -> list[DeviceInfo]:
        """List all currently attached ADB devices."""
        proc = self._run_adb(["devices", "-l"], timeout=10)
        output = proc.stdout.decode("utf-8", errors="replace")
        if proc.returncode != 0 and not output.strip():
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Lỗi adb devices: {err or proc.returncode}")
        return parse_adb_devices_output(output)

    def check_root(self, serial: str, timeout: int = 8) -> tuple[bool, str]:
        """Verify root access (`su -c id`) on a device."""
        try:
            proc = self._run_adb(
                ["-s", serial, "shell", "su", "-c", "id"],
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return False, "Timeout khi kiểm tra Root"
        combined = (
            proc.stdout.decode("utf-8", errors="replace")
            + "\n"
            + proc.stderr.decode("utf-8", errors="replace")
        ).strip()
        if "uid=0" in combined:
            return True, "OK"
        return False, combined or "Chưa cấp quyền Root"

    def inspect_device(self, serial: str, base_info: DeviceInfo | None = None) -> DeviceInfo:
        """Inspect root, Magisk/KSU version, box_for_magisk, settings.ini, and running state."""
        info = base_info or DeviceInfo(serial=serial, adb_state="device")
        if info.adb_state != "device":
            return info

        root_ok, root_msg = self.check_root(serial)
        info.root_ok = root_ok
        if not root_ok:
            info.root_info = "Chưa Root"
            info.status_text = f"Không có Root ({root_msg})"
            return info

        script = r"""
ROOT_VER=""
if command -v magisk >/dev/null 2>&1; then
  MV=$(magisk -v 2>/dev/null | head -n 1)
  ROOT_VER="Magisk ${MV}"
elif command -v ksud >/dev/null 2>&1; then
  KV=$(ksud -V 2>/dev/null | head -n 1)
  ROOT_VER="KSU ${KV}"
elif command -v apd >/dev/null 2>&1; then
  AV=$(apd -V 2>/dev/null | head -n 1)
  ROOT_VER="APatch ${AV}"
else
  ROOT_VER="Root OK"
fi
echo "__ROOT_VER__"
echo "$ROOT_VER"

echo "__MODEL__"
getprop ro.product.model 2>/dev/null

echo "__MODULE__"
if [ -f /data/adb/box/scripts/box.service ] || [ -d /data/adb/modules/box_for_root ]; then
  echo "1"
else
  echo "0"
fi

echo "__MIHOMO__"
if [ -f /data/adb/box/bin/xclash/mihomo ]; then
  echo "1"
else
  echo "0"
fi

echo "__NET__"
ROUTE=$(ip route get 8.8.8.8 2>/dev/null | head -n 1)
if [ -n "$ROUTE" ]; then
  echo "1"
else
  echo "0"
fi

echo "__RUNNING__"
RUN_FLAG="0"
if [ -f /data/adb/box/run/box.pid ]; then
  BPID=$(cat /data/adb/box/run/box.pid 2>/dev/null | tr -d '\r\n ')
  if [ -n "$BPID" ] && [ -d "/proc/$BPID" ]; then
    RUN_FLAG="1"
  fi
fi
if [ "$RUN_FLAG" = "0" ]; then
  if ps -ef 2>/dev/null | grep -E 'mihomo|/data/adb/box/clash|clash -d /data/adb/box' | grep -v grep >/dev/null 2>&1; then
    RUN_FLAG="1"
  fi
fi
echo "$RUN_FLAG"

echo "__SETTINGS_CR__"
if [ -f /data/adb/box/settings.ini ]; then
  tr -cd '\r' < /data/adb/box/settings.ini | wc -c
else
  echo "0"
fi

echo "__SETTINGS__"
if [ -f /data/adb/box/settings.ini ]; then
  cat /data/adb/box/settings.ini
else
  echo "__MISSING_FILE__"
fi

echo "__CONFIG__"
if [ -f /data/adb/box/clash/config.yaml ]; then
  cat /data/adb/box/clash/config.yaml
else
  echo "__MISSING_FILE__"
fi
echo "__END__"
"""
        try:
            rc, out, err = self.run_root_script(serial, script, timeout=20)
        except subprocess.TimeoutExpired:
            info.root_info = "Root OK"
            info.status_text = "Timeout khi đọc trạng thái thiết bị"
            return info

        sections = self._split_sections(
            out,
            [
                "__ROOT_VER__",
                "__MODEL__",
                "__MODULE__",
                "__MIHOMO__",
                "__NET__",
                "__RUNNING__",
                "__SETTINGS_CR__",
                "__SETTINGS__",
                "__CONFIG__",
                "__END__",
            ],
        )

        root_ver = sections.get("__ROOT_VER__", "").strip()
        info.root_info = root_ver or "Root OK"

        if not info.model:
            prop_model = sections.get("__MODEL__", "").strip()
            if prop_model:
                info.model = prop_model

        info.module_installed = sections.get("__MODULE__", "").strip() == "1"
        info.mihomo_exists = sections.get("__MIHOMO__", "").strip() == "1"
        info.has_network = sections.get("__NET__", "1").strip() == "1"
        info.service_running = sections.get("__RUNNING__", "").strip() == "1"

        cr_raw = sections.get("__SETTINGS_CR__", "0").strip()
        try:
            real_has_crlf = int(cr_raw) > 0
        except ValueError:
            real_has_crlf = False

        settings_raw = sections.get("__SETTINGS__", "")
        if "__MISSING_FILE__" in settings_raw or not settings_raw.strip():
            info.settings_ok = None if not info.module_installed else False
            info.settings_report = None
        else:
            report = inspect_settings_ini(settings_raw, has_crlf_override=real_has_crlf)
            info.settings_report = report
            info.settings_ok = bool(report["all_ok"])

        config_raw = sections.get("__CONFIG__", "")
        if "__MISSING_FILE__" not in config_raw and config_raw.strip():
            info.active_proxy = parse_clash_config_proxy(config_raw)
        else:
            info.active_proxy = None

        if rc != 0 and not sections:
            info.status_text = f"Lỗi đọc thông tin: {err.strip() or rc}"
        elif not info.module_installed:
            info.status_text = "Chưa cài module box_for_magisk"
        elif not info.mihomo_exists:
            info.status_text = "Thiếu nhân mihomo (/data/adb/box/bin/xclash/mihomo)"
        elif not info.has_network:
            info.status_text = "Chưa có Wi-Fi/Mạng" + (" (Proxy đang bật)" if info.service_running else "")
        elif info.service_running:
            info.status_text = "Proxy đang chạy"
        else:
            info.status_text = "Sẵn sàng (Proxy đang tắt)"

        return info

    @staticmethod
    def _split_sections(text: str, markers: list[str]) -> dict[str, str]:
        """Extract text blocks delimited by marker lines."""
        result: dict[str, str] = {}
        current: str | None = None
        buf: list[str] = []
        marker_set = set(markers)

        for line in text.replace("\r\n", "\n").split("\n"):
            stripped = line.strip()
            if stripped in marker_set:
                if current is not None:
                    result[current] = "\n".join(buf)
                current = stripped
                buf = []
                if stripped == "__END__":
                    current = None
                continue
            if current is not None:
                buf.append(line)

        if current is not None:
            result[current] = "\n".join(buf)
        return result

    def push_file_to_temp(
        self,
        serial: str,
        local_path: str | Path,
        filename_hint: str = "box_tmp",
        timeout: int = 60,
    ) -> str:
        """Push a local file to /data/local/tmp (fallback /sdcard) and return remote path."""
        uid = uuid.uuid4().hex[:10]
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename_hint)
        candidates = [
            f"/data/local/tmp/{uid}_{safe_name}",
            f"/sdcard/{uid}_{safe_name}",
        ]
        last_err = ""
        for remote_tmp in candidates:
            proc = self._run_adb(
                ["-s", serial, "push", str(local_path), remote_tmp],
                timeout=timeout,
            )
            if proc.returncode == 0:
                return remote_tmp
            last_err = (
                proc.stderr.decode("utf-8", errors="replace")
                or proc.stdout.decode("utf-8", errors="replace")
            ).strip()
        raise RuntimeError(f"adb push thất bại: {last_err}")

    def push_root_file(
        self,
        serial: str,
        content_bytes: bytes,
        remote_path: str,
        mode: str = "644",
    ) -> None:
        """Push bytes via temp directory then move to root-protected path with chmod."""
        fd, tmp_local = tempfile.mkstemp(prefix="proxytool_", suffix=".tmp")
        os.close(fd)
        try:
            Path(tmp_local).write_bytes(content_bytes)
            remote_tmp = self.push_file_to_temp(
                serial,
                tmp_local,
                filename_hint=Path(remote_path).name,
            )
            remote_dir = remote_path.rsplit("/", 1)[0]
            script = (
                f'mkdir -p "{remote_dir}"\n'
                f'chmod 0755 "{remote_dir}" 2>/dev/null || true\n'
                f'mv -f "{remote_tmp}" "{remote_path}"\n'
                f'chmod {mode} "{remote_path}"\n'
                f'chown root:net_admin "{remote_path}" 2>/dev/null || true\n'
            )
            rc, out, err = self.run_root_script(serial, script, timeout=20)
            if rc != 0:
                raise RuntimeError(
                    f"Không thể ghi {remote_path}: {(err or out).strip() or rc}"
                )
        finally:
            try:
                os.remove(tmp_local)
            except OSError:
                pass

    def get_device_arch(self, serial: str) -> str:
        """Detect Android device CPU architecture normalized to arm64/armv7/x86_64/x86."""
        rc, out, _ = self.run_root_script(
            serial,
            'ABI=$(getprop ro.product.cpu.abi 2>/dev/null | tr -d "\\r\\n ")\n'
            'if [ -z "$ABI" ]; then ABI=$(uname -m 2>/dev/null | tr -d "\\r\\n "); fi\n'
            'echo "$ABI"\n',
            timeout=10,
        )
        raw = (out or "").strip().splitlines()[-1].strip() if out and out.strip() else ""
        if rc != 0 and not raw:
            raise RuntimeError(f"Không xác định được kiến trúc CPU của {serial}.")
        return normalize_android_arch(raw)

    def push_kernel_binaries(
        self,
        serial: str,
        mihomo_local_path: str | Path | None = None,
        curl_local_path: str | Path | None = None,
        log_cb: Callable[[str], None] | None = None,
    ) -> tuple[bool, str]:
        """Push cached mihomo and/or static curl binaries onto the Android device."""
        pushed_parts: list[str] = []
        cmds: list[str] = []

        if mihomo_local_path:
            mp = Path(mihomo_local_path)
            if not mp.is_file():
                return False, f"Không tìm thấy tệp mihomo: {mp}"
            if log_cb:
                log_cb(f"[{serial}] Đang đẩy nhân mihomo ({mp.name})...")
            remote_mihomo_tmp = self.push_file_to_temp(
                serial,
                mp,
                filename_hint="mihomo",
                timeout=120,
            )
            cmds.extend(
                [
                    'mkdir -p "/data/adb/box/bin/xclash"',
                    f'mv -f "{remote_mihomo_tmp}" "{MIHOMO_BIN_PATH}"',
                    f'chmod 0755 "{MIHOMO_BIN_PATH}"',
                    f'chown root:net_admin "{MIHOMO_BIN_PATH}" 2>/dev/null || true',
                    f'ln -sf "{MIHOMO_BIN_PATH}" "{BOX_DIR}/bin/clash"',
                    'for MP in /data/adb/modules/box_for_root/module.prop /data/adb/modules_update/box_for_root/module.prop; do',
                    '  [ -f "$MP" ] && sed -i "s/\\[ 😱 Module installed but manual Kernel download required \\] //g" "$MP" 2>/dev/null || true',
                    'done',
                ]
            )
            pushed_parts.append("mihomo")

        if curl_local_path:
            cp = Path(curl_local_path)
            if not cp.is_file():
                return False, f"Không tìm thấy tệp curl: {cp}"
            if log_cb:
                log_cb(f"[{serial}] Đang đẩy curl tĩnh ({cp.name})...")
            remote_curl_tmp = self.push_file_to_temp(
                serial,
                cp,
                filename_hint="curl",
                timeout=60,
            )
            cmds.extend(
                [
                    'mkdir -p "/data/adb/box/bin"',
                    f'mv -f "{remote_curl_tmp}" "{BOX_DIR}/bin/curl"',
                    f'chmod 0755 "{BOX_DIR}/bin/curl"',
                    f'chown root:net_admin "{BOX_DIR}/bin/curl" 2>/dev/null || true',
                ]
            )
            pushed_parts.append("curl")

        if not cmds:
            return True, "Không có tệp binary nào cần đẩy."

        if mihomo_local_path:
            cmds.append(f'[ -x "{MIHOMO_BIN_PATH}" ] || exit 3')

        rc, out, err = self.run_root_script(serial, "\n".join(cmds), timeout=30)
        if rc != 0:
            return False, f"Đẩy binary thất bại (mã {rc}): {(err or out).strip()}"
        return True, f"Đã cài binary: {', '.join(pushed_parts)}"

    def install_magisk_module(
        self,
        serial: str,
        local_zip_path: str,
        reboot: bool = False,
        log_cb: Callable[[str], None] | None = None,
        silent_mode: bool = True,
        install_mihomo: bool = True,
        install_curl: bool = True,
        mihomo_local_path: str = "",
        curl_local_path: str = "",
        ensure_settings: bool = True,
        kernel_cache_dir: str | Path | None = None,
    ) -> tuple[bool, str]:
        """Push module .zip (optionally silent-patched), install via magisk/ksud/apd, and push mihomo/curl."""
        zip_path = Path(local_zip_path)
        if not zip_path.is_file():
            return False, f"Không tìm thấy tệp module: {local_zip_path}"

        cache_dir = Path(kernel_cache_dir) if kernel_cache_dir else DEFAULT_KERNEL_CACHE_DIR
        install_zip_path: Path = zip_path
        temp_patched = False

        try:
            if silent_mode:
                try:
                    install_zip_path, temp_patched = prepare_silent_module_zip(zip_path)
                    if temp_patched and log_cb:
                        log_cb(f"[{serial}] Đã tạo bản ZIP tự động (bỏ qua chờ phím Tăng/Giảm âm lượng).")
                except Exception as exc:
                    return False, f"Không thể vá ZIP cài đặt tự động: {exc}"

            if log_cb:
                log_cb(f"[{serial}] Đang đẩy tệp module {zip_path.name}...")

            try:
                remote_zip = self.push_file_to_temp(
                    serial,
                    install_zip_path,
                    filename_hint=zip_path.name,
                    timeout=120,
                )
            except Exception as exc:
                return False, str(exc)
        finally:
            if temp_patched:
                try:
                    install_zip_path.unlink(missing_ok=True)
                except OSError:
                    pass

        if log_cb:
            log_cb(f"[{serial}] Đang cài đặt module Magisk...")

        script = f"""
ZIP="{remote_zip}"
RC=1
if command -v magisk >/dev/null 2>&1; then
  magisk --install-module "$ZIP" 2>&1
  RC=$?
elif command -v ksud >/dev/null 2>&1; then
  ksud module install "$ZIP" 2>&1
  RC=$?
elif command -v apd >/dev/null 2>&1; then
  apd module install "$ZIP" 2>&1
  RC=$?
else
  echo "Không tìm thấy magisk / ksud / apd CLI trên thiết bị."
  RC=127
fi
rm -f "$ZIP" 2>/dev/null || true
exit $RC
"""
        try:
            rc, out, err = self.run_root_script(serial, script, timeout=180)
        except subprocess.TimeoutExpired:
            return False, "Timeout khi cài đặt module Magisk."

        combined = "\n".join(part for part in (out.strip(), err.strip()) if part).strip()
        if rc != 0:
            return False, f"Cài module thất bại (mã {rc}): {combined}"

        summary_parts = ["Đã cài module"]

        if install_mihomo or install_curl:
            try:
                arch = self.get_device_arch(serial)
                if log_cb:
                    log_cb(f"[{serial}] Kiến trúc CPU thiết bị: {arch}")
            except Exception as exc:
                return False, f"Đã cài module nhưng lỗi đọc kiến trúc CPU: {exc}"

            resolved_mihomo: str | None = None
            resolved_curl: str | None = None

            if install_mihomo:
                if mihomo_local_path and Path(mihomo_local_path).is_file():
                    resolved_mihomo = mihomo_local_path
                else:
                    if log_cb:
                        log_cb(f"[{serial}] Đang chuẩn bị nhân mihomo ({arch}) từ cache PC...")
                    ok_m, res_m = self.download_mihomo_binary(arch, cache_dir)
                    if not ok_m:
                        return False, f"Đã cài module nhưng lỗi chuẩn bị mihomo: {res_m}"
                    resolved_mihomo = res_m

            if install_curl:
                if curl_local_path and Path(curl_local_path).is_file():
                    resolved_curl = curl_local_path
                else:
                    if log_cb:
                        log_cb(f"[{serial}] Đang chuẩn bị curl tĩnh ({arch}) từ cache PC...")
                    ok_c, res_c = self.download_curl_binary(arch, cache_dir)
                    if ok_c:
                        resolved_curl = res_c
                    else:
                        if log_cb:
                            log_cb(f"[{serial}] Cảnh báo: bỏ qua curl vì tải lỗi ({res_c}).")

            ok_push, push_msg = self.push_kernel_binaries(
                serial,
                mihomo_local_path=resolved_mihomo,
                curl_local_path=resolved_curl,
                log_cb=log_cb,
            )
            if not ok_push:
                return False, f"Đã cài module nhưng {push_msg}"
            if resolved_mihomo:
                summary_parts.append("mihomo")
            if resolved_curl:
                summary_parts.append("curl")

        if ensure_settings:
            try:
                ok_set, set_msg, _ = self.fix_settings_ini(serial)
                if log_cb:
                    log_cb(f"[{serial}] {set_msg}")
                if ok_set:
                    summary_parts.append("settings.ini chuẩn")
            except Exception as exc:
                if log_cb:
                    log_cb(f"[{serial}] Cảnh báo: chưa chuẩn hóa được settings.ini ({exc}).")

        summary = " + ".join(summary_parts)

        if reboot:
            if log_cb:
                log_cb(f"[{serial}] Cài xong, đang khởi động lại thiết bị...")
            try:
                self._run_adb(["-s", serial, "reboot"], timeout=15)
            except Exception as exc:
                return True, f"{summary} nhưng lỗi khi reboot: {exc}"
            return True, f"{summary} — đang khởi động lại thiết bị."

        return True, f"{summary} thành công (khởi động lại máy nếu mới cài lần đầu)."

    @staticmethod
    def download_mihomo_binary(
        arch: str,
        cache_dir: str | Path = DEFAULT_KERNEL_CACHE_DIR,
        force: bool = False,
    ) -> tuple[bool, str]:
        """Download and cache latest Mihomo ELF binary for the requested Android arch."""
        norm_arch = normalize_android_arch(arch)
        platform, mihomo_arch = _MIHOMO_ARCH_MAP[norm_arch]
        target = Path(cache_dir) / norm_arch / "mihomo"
        ver_file = target.with_suffix(".version")

        with _get_download_lock("mihomo", norm_arch):
            if not force and target.is_file() and target.stat().st_size > 1_000_000:
                with target.open("rb") as fp:
                    if fp.read(4) == b"\x7fELF":
                        return True, str(target)

            try:
                tag = _resolve_github_latest_tag("MetaCubeX/mihomo")
                url = f"https://github.com/MetaCubeX/mihomo/releases/download/{tag}/mihomo-{platform}-{mihomo_arch}-{tag}.gz"
                resp = requests.get(url, headers={"User-Agent": "proxy-tool"}, timeout=60)
                resp.raise_for_status()
                binary = gzip.decompress(resp.content)
                if not binary.startswith(b"\x7fELF"):
                    return False, "Tệp mihomo tải về không phải định dạng ELF hợp lệ."

                target.parent.mkdir(parents=True, exist_ok=True)
                tmp_target = target.with_suffix(".tmp")
                tmp_target.write_bytes(binary)
                tmp_target.replace(target)
                ver_file.write_text(tag, encoding="utf-8")
                return True, str(target)
            except Exception as exc:
                return False, f"Tải mihomo ({norm_arch}) thất bại: {exc}"

    @staticmethod
    def download_curl_binary(
        arch: str,
        cache_dir: str | Path = DEFAULT_KERNEL_CACHE_DIR,
        force: bool = False,
    ) -> tuple[bool, str]:
        """Download and cache latest static curl ELF binary for the requested Android arch."""
        norm_arch = normalize_android_arch(arch)
        curl_arch = _CURL_ARCH_MAP[norm_arch]
        target = Path(cache_dir) / norm_arch / "curl"
        ver_file = target.with_suffix(".version")

        with _get_download_lock("curl", norm_arch):
            if not force and target.is_file() and target.stat().st_size > 100_000:
                with target.open("rb") as fp:
                    if fp.read(4) == b"\x7fELF":
                        return True, str(target)

            try:
                tag = _resolve_github_latest_tag("stunnel/static-curl")
                url = f"https://github.com/stunnel/static-curl/releases/download/{tag}/curl-linux-{curl_arch}-glibc-{tag}.tar.xz"
                resp = requests.get(url, headers={"User-Agent": "proxy-tool"}, timeout=60)
                resp.raise_for_status()

                binary: bytes | None = None
                with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r:xz") as tf:
                    for member in tf.getmembers():
                        if member.isfile() and Path(member.name).name == "curl":
                            extracted = tf.extractfile(member)
                            if extracted is not None:
                                binary = extracted.read()
                                break
                if not binary or not binary.startswith(b"\x7fELF"):
                    return False, "Không tìm thấy tệp ELF 'curl' hợp lệ trong gói tải về."

                target.parent.mkdir(parents=True, exist_ok=True)
                tmp_target = target.with_suffix(".tmp")
                tmp_target.write_bytes(binary)
                tmp_target.replace(target)
                ver_file.write_text(tag, encoding="utf-8")
                return True, str(target)
            except Exception as exc:
                return False, f"Tải curl tĩnh ({norm_arch}) thất bại: {exc}"

    @staticmethod
    def download_latest_box_module(dest_dir: str | Path) -> tuple[bool, str]:
        """Download latest box_for_magisk release zip from GitHub (avoids API rate limits)."""
        repo = "taamarin/box_for_magisk"
        download_url: str | None = None
        asset_name: str | None = None

        try:
            tag = _resolve_github_latest_tag(repo)
            assets_resp = requests.get(
                f"https://github.com/{repo}/releases/expanded_assets/{tag}",
                headers={"User-Agent": "proxy-tool"},
                timeout=15,
            )
            assets_resp.raise_for_status()
            matches = re.findall(
                r'href="(/[^"]+/releases/download/[^"]+\.zip)"',
                assets_resp.text,
            )
            if matches:
                chosen_path = matches[0]
                for rel_path in matches:
                    low = rel_path.lower()
                    if "all" in low or "full" in low or "lite" not in low:
                        chosen_path = rel_path
                        break
                download_url = f"https://github.com{chosen_path}"
                asset_name = chosen_path.rsplit("/", 1)[-1]
        except Exception:
            pass

        if not download_url or not asset_name:
            try:
                api_url = f"https://api.github.com/repos/{repo}/releases/latest"
                resp = requests.get(
                    api_url,
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "proxy-tool"},
                    timeout=15,
                )
                resp.raise_for_status()
                release = resp.json()
            except Exception as exc:
                return False, f"Không thể truy vấn GitHub Release: {exc}"

            assets = release.get("assets") or []
            zip_assets = [
                a for a in assets if isinstance(a, dict) and str(a.get("name", "")).lower().endswith(".zip")
            ]
            if not zip_assets:
                return False, "Không tìm thấy tệp .zip trong bản phát hành mới nhất."

            chosen = zip_assets[0]
            for asset in zip_assets:
                name_lower = str(asset.get("name", "")).lower()
                if "all" in name_lower or "full" in name_lower or "lite" not in name_lower:
                    chosen = asset
                    break
            download_url = chosen.get("browser_download_url")
            asset_name = str(chosen.get("name", "box_for_magisk.zip"))

        if not download_url:
            return False, "Thiếu URL tải xuống trong release metadata."

        out_dir = Path(dest_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / asset_name

        try:
            with requests.get(download_url, stream=True, timeout=60) as dl:
                dl.raise_for_status()
                with out_file.open("wb") as fp:
                    for chunk in dl.iter_content(chunk_size=65536):
                        if chunk:
                            fp.write(chunk)
        except Exception as exc:
            return False, f"Tải tệp module thất bại: {exc}"

        return True, str(out_file)

    def check_settings_ini(self, serial: str) -> tuple[bool, dict[str, Any], str]:
        """Read and inspect /data/adb/box/settings.ini on a device."""
        script = f"""
if [ ! -f "{SETTINGS_INI_PATH}" ]; then
  echo "__MISSING__"
  exit 2
fi
echo "__CR_COUNT__"
tr -cd '\\r' < "{SETTINGS_INI_PATH}" | wc -c
echo "__BODY__"
cat "{SETTINGS_INI_PATH}"
echo "__END__"
"""
        rc, out, err = self.run_root_script(serial, script, timeout=15)
        if "__MISSING__" in out or rc == 2:
            empty_report = inspect_settings_ini("")
            return False, empty_report, ""
        if rc != 0 and not out.strip():
            raise RuntimeError(f"Không thể đọc settings.ini: {err.strip() or rc}")

        sections = self._split_sections(out, ["__CR_COUNT__", "__BODY__", "__END__"])
        cr_str = sections.get("__CR_COUNT__", "0").strip()
        try:
            has_crlf = int(cr_str) > 0
        except ValueError:
            has_crlf = False
        body = sections.get("__BODY__", out.replace("\r\n", "\n"))
        report = inspect_settings_ini(body, has_crlf_override=has_crlf)
        return True, report, body

    def fix_settings_ini(self, serial: str) -> tuple[bool, str, dict[str, Any]]:
        """Patch /data/adb/box/settings.ini to required tproxy/mihomo values (LF endings)."""
        exists, report, raw_content = self.check_settings_ini(serial)
        if not exists:
            return False, f"Không tìm thấy {SETTINGS_INI_PATH} (cần cài module box_for_magisk trước).", report

        if report["all_ok"] and not report["has_crlf"]:
            return True, "settings.ini đã đạt chuẩn, không cần sửa.", report

        patched = patch_settings_ini(raw_content)
        self.push_root_file(serial, patched.encode("utf-8"), SETTINGS_INI_PATH, mode="644")

        _, verify_report, _ = self.check_settings_ini(serial)
        if verify_report["all_ok"]:
            return True, "Đã chuẩn hóa settings.ini thành công.", verify_report
        return False, "Đã ghi settings.ini nhưng xác minh vẫn còn mục chưa khớp.", verify_report

    def is_proxy_running(self, serial: str) -> bool:
        """Check whether Mihomo/Clash service is currently running on the device."""
        script = """
if [ -f /data/adb/box/run/box.pid ]; then
  BPID=$(cat /data/adb/box/run/box.pid 2>/dev/null | tr -d '\\r\\n ')
  if [ -n "$BPID" ] && [ -d "/proc/$BPID" ]; then
    echo "RUNNING"
    exit 0
  fi
fi
if ps -ef 2>/dev/null | grep -E 'mihomo|/data/adb/box/clash|clash -d /data/adb/box' | grep -v grep >/dev/null 2>&1; then
  echo "RUNNING"
  exit 0
fi
echo "STOPPED"
"""
        rc, out, _ = self.run_root_script(serial, script, timeout=12)
        return rc == 0 and "RUNNING" in out

    def stop_proxy(self, serial: str) -> tuple[bool, str]:
        """Disable iptables rules and stop box_for_magisk service safely."""
        script = f"""
if [ -x "{BOX_IPTABLES_SCRIPT}" ]; then
  "{BOX_IPTABLES_SCRIPT}" disable 2>&1 || true
fi
if [ -x "{BOX_SERVICE_SCRIPT}" ]; then
  "{BOX_SERVICE_SCRIPT}" stop 2>&1 || true
fi
"""
        rc, out, err = self.run_root_script(serial, script, timeout=25)
        combined = "\n".join(part for part in (out.strip(), err.strip()) if part)

        # Explicitly ignore the known benign warning when stopping an already stopped service
        filtered_lines = [
            line for line in combined.splitlines() if BENIGN_STOP_ERROR not in line
        ]
        clean_log = "\n".join(filtered_lines).strip()

        time.sleep(0.5)
        if self.is_proxy_running(serial):
            return False, f"Dịch vụ vẫn đang chạy sau lệnh dừng.\n{clean_log}"

        if rc != 0 and BENIGN_STOP_ERROR not in combined:
            return False, f"Lỗi khi dừng dịch vụ: {clean_log or rc}"

        return True, "Đã tắt dịch vụ Proxy và xóa luật iptables."

    @staticmethod
    def check_proxy_tcp(proxy: ProxyConfig, timeout: float = 3.5) -> tuple[bool, str]:
        """Test TCP reachability to the proxy host:port from the Windows PC."""
        if not proxy.host or not proxy.port:
            return False, "Thiếu host/port"
        try:
            with socket.create_connection((proxy.host, int(proxy.port)), timeout=timeout):
                return True, "OK"
        except Exception as exc:
            return False, str(exc)

    def get_last_clash_error(self, serial: str) -> str:
        """Read recent warning/error from /data/adb/box/run/clash.log for clearer diagnostics."""
        script = f'tail -n 15 "{BOX_DIR}/run/clash.log" 2>/dev/null || true'
        try:
            _, out, _ = self.run_root_script(serial, script, timeout=10)
        except Exception:
            return ""
        lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
        for line in reversed(lines):
            if "Mihomo shutting down" in line:
                continue
            if "level=error" in line or "level=warning" in line:
                match = re.search(r'msg="(.+)"$', line)
                return match.group(1) if match else line
        return ""

    def check_external_ip(self, serial: str, timeout: int = 15) -> tuple[bool, str]:
        """Check device outbound public IP via root, preferring Android native curl over glibc curl."""
        script = """
for cmd in \
  "/system/bin/curl -s --max-time 8 https://api.ipify.org" \
  "curl -s --max-time 8 https://api.ipify.org" \
  "/system/bin/curl -s --max-time 8 https://ifconfig.me/ip" \
  "/data/adb/magisk/busybox wget -qO- -T 8 http://api.ipify.org"
do
  BIN=${cmd%% *}
  if [ -x "$BIN" ] || command -v "$BIN" >/dev/null 2>&1; then
    OUT=$($cmd 2>/dev/null | tr -d '\\r\\n ')
    if [ -n "$OUT" ]; then
      echo "$OUT"
      exit 0
    fi
  fi
done
if [ -x /data/adb/box/bin/curl ]; then
  if [ -f /etc/resolv.conf ] || [ -f /system/etc/resolv.conf ]; then
    OUT=$(/data/adb/box/bin/curl -s --max-time 8 https://api.ipify.org 2>/dev/null | tr -d '\\r\\n ')
    if [ -n "$OUT" ]; then
      echo "$OUT"
      exit 0
    fi
  fi
  IPIFY_IP=$(/data/adb/magisk/busybox nslookup api.ipify.org 8.8.8.8 2>/dev/null | grep -E "Address" | tail -n 1 | awk '{print $3}')
  if [ -n "$IPIFY_IP" ]; then
    OUT=$(/data/adb/box/bin/curl -s --resolve "api.ipify.org:443:$IPIFY_IP" --max-time 8 https://api.ipify.org 2>/dev/null | tr -d '\\r\\n ')
    if [ -n "$OUT" ]; then
      echo "$OUT"
      exit 0
    fi
  fi
fi
exit 1
"""
        try:
            rc, out, _ = self.run_root_script(serial, script, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "Timeout khi kiểm tra IP"

        candidate = (out or "").strip().splitlines()[-1].strip() if out and out.strip() else ""
        if rc == 0 and _is_ip_literal(candidate):
            return True, candidate
        return False, candidate or "Không lấy được IP đầu ra"

    def apply_proxy(
        self,
        serial: str,
        proxy: ProxyConfig,
        ensure_settings: bool = True,
        verify_ip: bool = True,
        wait_seconds: float = 2.5,
        log_cb: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute full pipeline to configure and start proxy on a device."""
        result: dict[str, Any] = {
            "ok": False,
            "ip": "",
            "ip_match": None,
            "running": False,
            "settings_ok": None,
            "message": "",
        }

        def log(msg: str) -> None:
            if log_cb:
                log_cb(f"[{serial}] {msg}")

        root_ok, root_msg = self.check_root(serial)
        if not root_ok:
            result["message"] = f"Không có quyền Root: {root_msg}"
            return result

        check_script = f"""
[ -x "{BOX_SERVICE_SCRIPT}" ] && [ -f "{MIHOMO_BIN_PATH}" ] && echo "OK" || echo "MISSING"
"""
        _, chk_out, _ = self.run_root_script(serial, check_script, timeout=10)
        if "OK" not in chk_out:
            result["message"] = "Thiếu box_for_magisk hoặc nhân mihomo trên thiết bị."
            return result

        log(f"Đang kiểm tra kết nối TCP tới proxy {proxy.host}:{proxy.port} từ PC...")
        pc_tcp_ok, pc_tcp_err = self.check_proxy_tcp(proxy, timeout=3.5)
        result["pc_tcp_ok"] = pc_tcp_ok
        if not pc_tcp_ok:
            log(f"Cảnh báo: không kết nối được {proxy.host}:{proxy.port} từ PC ({pc_tcp_err}). Vẫn tiếp tục áp dụng...")

        log("Đang dừng dịch vụ cũ...")
        stopped, stop_msg = self.stop_proxy(serial)
        if not stopped:
            result["message"] = stop_msg
            return result

        if ensure_settings:
            log("Kiểm tra & chuẩn hóa settings.ini...")
            ok_set, set_msg, _ = self.fix_settings_ini(serial)
            result["settings_ok"] = ok_set
            if not ok_set:
                result["message"] = set_msg
                return result

        log(f"Đang ghi config.yaml ({proxy.to_display_string()})...")
        yaml_text = generate_clash_config(proxy)
        self.push_root_file(serial, yaml_text.encode("utf-8"), CLASH_CONFIG_PATH, mode="644")

        log("Đang kiểm tra cú pháp cấu hình (box.tool check)...")
        rc_chk, out_chk, err_chk = self.run_root_script(
            serial,
            f'"{BOX_TOOL_SCRIPT}" check 2>&1',
            timeout=25,
        )
        chk_combined = "\n".join(p for p in (out_chk.strip(), err_chk.strip()) if p)
        chk_lower = chk_combined.lower()
        if rc_chk != 0 or ("fatal" in chk_lower or "[error]" in chk_lower) and "successful" not in chk_lower:
            result["message"] = f"Kiểm tra cấu hình thất bại:\n{chk_combined}"
            return result

        log("Đang khởi chạy Mihomo & bật tproxy iptables...")
        start_script = f"""
"{BOX_SERVICE_SCRIPT}" start 2>&1
RC1=$?
if [ $RC1 -ne 0 ]; then
  exit $RC1
fi
"{BOX_IPTABLES_SCRIPT}" enable 2>&1
exit $?
"""
        rc_start, out_start, err_start = self.run_root_script(serial, start_script, timeout=30)
        start_combined = "\n".join(p for p in (out_start.strip(), err_start.strip()) if p)
        if rc_start != 0:
            result["message"] = f"Khởi động dịch vụ thất bại:\n{start_combined}"
            return result

        time.sleep(0.5)
        running = self.is_proxy_running(serial)
        result["running"] = running
        if not running:
            result["message"] = "Đã chạy lệnh start nhưng tiến trình Mihomo không hoạt động."
            return result

        if not verify_ip:
            result["ok"] = True
            result["message"] = "Đã bật Proxy thành công."
            return result

        log(f"Đợi {wait_seconds:.1f}s để kiểm tra IP đầu ra...")
        time.sleep(wait_seconds)
        ip_ok, ip_val = self.check_external_ip(serial)
        if not ip_ok:
            result["ok"] = False
            result["ip"] = ""
            _, net_out, _ = self.run_root_script(
                serial,
                'ip route get 8.8.8.8 2>/dev/null | head -n 1',
                timeout=8,
            )
            if not (net_out or "").strip():
                result["message"] = "Thiết bị chưa có kết nối mạng (Wi-Fi/4G)"
            else:
                clash_err = self.get_last_clash_error(serial)
                if clash_err:
                    result["message"] = f"Proxy không kết nối được ({proxy.host}:{proxy.port}): {clash_err}"
                else:
                    result["message"] = f"Dịch vụ đã chạy nhưng không kiểm tra được IP: {ip_val}"
            return result

        result["ip"] = ip_val
        if _is_ip_literal(proxy.host):
            if ip_val == proxy.host:
                result["ip_match"] = True
                result["ok"] = True
                result["message"] = f"Thành công (IP khớp: {ip_val})"
            else:
                result["ip_match"] = False
                result["ok"] = True
                result["message"] = f"Đã bật Proxy (IP ra: {ip_val}, khác {proxy.host} - có thể là proxy xoay)"
        else:
            result["ip_match"] = None
            result["ok"] = True
            result["message"] = f"Thành công (IP đầu ra: {ip_val})"

        return result

    def read_package_list(self, serial: str) -> tuple[str, list[str]]:
        """Read mode and packages from /data/adb/box/package.list.cfg."""
        script = f'cat "{PACKAGE_LIST_PATH}" 2>/dev/null || true'
        _, out, _ = self.run_root_script(serial, script, timeout=15)
        return parse_package_list_cfg(out)

    def write_package_list(self, serial: str, mode: str, packages: list[str]) -> None:
        """Write /data/adb/box/package.list.cfg on the device with LF endings."""
        cfg = generate_package_list_cfg(mode, packages)
        self.push_root_file(serial, cfg.encode("utf-8"), PACKAGE_LIST_PATH, mode="644")
