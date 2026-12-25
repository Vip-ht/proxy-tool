"""YAML config generator, settings.ini inspector/patcher, and package.list.cfg helpers."""

from __future__ import annotations

import re
from typing import Any

import yaml

from proxy_parser import ProxyConfig

REQUIRED_SETTINGS_INI: dict[str, str] = {
    "bin_name": "clash",
    "xclash_option": "mihomo",
    "network_mode": "tproxy",
    "tproxy_port": "9898",
    "redir_port": "9797",
    "ipv6": "false",
}

_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def generate_clash_config(proxy: ProxyConfig) -> str:
    """Generate Mihomo/Clash config.yaml text with strict LF line endings."""
    if not proxy.host or not proxy.port:
        raise ValueError("Proxy phải có đầy đủ Host/IP và Port.")

    proxy_entry: dict[str, Any] = {
        "name": "Proxy-Chinh",
        "type": proxy.protocol,
        "server": proxy.host,
        "port": int(proxy.port),
    }
    if proxy.username:
        proxy_entry["username"] = str(proxy.username)
    if proxy.password:
        proxy_entry["password"] = str(proxy.password)
    if proxy.protocol == "socks5":
        proxy_entry["udp"] = bool(proxy.udp)

    doc: dict[str, Any] = {
        "mixed-port": 7890,
        "tproxy-port": 9898,
        "redir-port": 9797,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "ipv6": False,
        "dns": {
            "enable": True,
            "listen": "0.0.0.0:1053",
            "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            "default-nameserver": ["8.8.8.8", "1.1.1.1"],
            "nameserver": ["8.8.8.8", "1.1.1.1"],
        },
        "proxies": [proxy_entry],
        "proxy-groups": [
            {
                "name": "PROXY",
                "type": "select",
                "proxies": ["Proxy-Chinh"],
            }
        ],
        "rules": ["MATCH,PROXY"],
    }

    rendered = yaml.safe_dump(
        doc,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        line_break="\n",
    )
    return rendered.replace("\r\n", "\n")


def parse_clash_config_proxy(yaml_text: str) -> ProxyConfig | None:
    """Extract the first proxy entry from Clash/Mihomo config.yaml."""
    if not yaml_text or not yaml_text.strip():
        return None
    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    proxies = data.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        return None
    first = proxies[0]
    if not isinstance(first, dict):
        return None

    server = str(first.get("server", "")).strip()
    try:
        port = int(first.get("port", 0) or 0)
    except (TypeError, ValueError):
        return None
    if not server or not (1 <= port <= 65535):
        return None

    proto = str(first.get("type", "socks5")).strip().lower()
    if proto not in ("socks5", "http"):
        proto = "socks5"

    return ProxyConfig(
        protocol=proto,
        host=server,
        port=port,
        username=str(first.get("username", "") or "").strip(),
        password=str(first.get("password", "") or ""),
        udp=bool(first.get("udp", proto == "socks5")),
    )


def _extract_shell_value(raw_rhs: str) -> str:
    """Extract shell-assigned value, stripping unquoted inline comments and outer quotes."""
    s = raw_rhs.strip()
    if not s:
        return ""

    if s[0] in ('"', "'"):
        quote = s[0]
        buf: list[str] = []
        escaped = False
        for ch in s[1:]:
            if escaped:
                buf.append(ch)
                escaped = False
                continue
            if ch == "\\" and quote == '"':
                escaped = True
                continue
            if ch == quote:
                return "".join(buf)
            buf.append(ch)
        return "".join(buf)

    # Unquoted value: stop at first unescaped '#'
    for idx, ch in enumerate(s):
        if ch == "#" and (idx == 0 or s[idx - 1].isspace()):
            return s[:idx].strip()
    return s.strip()


def inspect_settings_ini(
    content: str,
    required: dict[str, str] | None = None,
    has_crlf_override: bool | None = None,
) -> dict[str, Any]:
    """Inspect /data/adb/box/settings.ini against required key-value settings."""
    target = required or REQUIRED_SETTINGS_INI
    has_crlf = ("\r\n" in content) if has_crlf_override is None else bool(has_crlf_override)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")

    parsed_values: dict[str, str] = {}
    for raw_line in normalized.split("\n"):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _ASSIGN_RE.match(raw_line)
        if match:
            key, rhs = match.group(1), match.group(2)
            parsed_values[key] = _extract_shell_value(rhs)

    items: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    mismatched: list[str] = []

    for key, expected in target.items():
        actual = parsed_values.get(key)
        ok = actual == expected
        items[key] = {
            "expected": expected,
            "actual": actual,
            "ok": ok,
        }
        if actual is None:
            missing.append(key)
        elif not ok:
            mismatched.append(key)

    all_ok = (not missing) and (not mismatched) and (not has_crlf)
    return {
        "all_ok": all_ok,
        "has_crlf": has_crlf,
        "items": items,
        "missing": missing,
        "mismatched": mismatched,
    }


def patch_settings_ini(
    content: str,
    overrides: dict[str, str] | None = None,
) -> str:
    """Update required keys in settings.ini while preserving unrelated lines and LF endings."""
    target = dict(REQUIRED_SETTINGS_INI)
    if overrides:
        target.update(overrides)

    normalized = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    seen_keys: set[str] = set()
    output_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            output_lines.append(line)
            continue
        match = _ASSIGN_RE.match(line)
        if match and match.group(1) in target:
            key = match.group(1)
            seen_keys.add(key)
            output_lines.append(f'{key}="{target[key]}"')
        else:
            output_lines.append(line)

    missing_keys = [k for k in target if k not in seen_keys]
    if missing_keys:
        if output_lines and output_lines[-1].strip():
            output_lines.append("")
        for key in missing_keys:
            output_lines.append(f'{key}="{target[key]}"')

    result = "\n".join(output_lines)
    if not result.endswith("\n"):
        result += "\n"
    return result


def parse_package_list_cfg(content: str) -> tuple[str, list[str]]:
    """Parse /data/adb/box/package.list.cfg into (mode, packages)."""
    mode = "blacklist"
    packages: list[str] = []
    normalized = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("mode:"):
            candidate = line.split(":", 1)[1].strip().lower()
            if candidate in ("blacklist", "whitelist"):
                mode = candidate
            continue
        packages.append(line)
    return mode, packages


def generate_package_list_cfg(mode: str, packages: list[str]) -> str:
    """Generate /data/adb/box/package.list.cfg content with strict LF endings."""
    clean_mode = (mode or "blacklist").strip().lower()
    if clean_mode not in ("blacklist", "whitelist"):
        clean_mode = "blacklist"

    lines = [
        "# black/white list mode.",
        f"mode:{clean_mode}",
        "# package_name (e.g. com.example.app or 0:com.example.app)",
    ]
    for pkg in packages:
        clean_pkg = pkg.strip()
        if clean_pkg and not clean_pkg.startswith("#"):
            lines.append(clean_pkg)
    return "\n".join(lines) + "\n"
