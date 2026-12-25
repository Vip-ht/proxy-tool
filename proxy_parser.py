"""Proxy configuration model and parser for multiple text/CSV formats."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUPPORTED_PROTOCOLS = ("socks5", "http")


@dataclass
class ProxyConfig:
    """Represents a proxy configuration assigned to an Android device."""

    protocol: str = "socks5"
    host: str = ""
    port: int = 0
    username: str = ""
    password: str = ""
    udp: bool = True

    def __post_init__(self) -> None:
        self.protocol = (self.protocol or "socks5").strip().lower()
        self.host = (self.host or "").strip()
        self.port = int(self.port) if self.port else 0
        self.username = (self.username or "").strip()
        self.password = self.password or ""
        self.udp = bool(self.udp)

    def to_quick_string(self) -> str:
        """Return compact host:port or host:port:username:password representation."""
        if not self.host or not self.port:
            return ""
        if self.username or self.password:
            return f"{self.host}:{self.port}:{self.username}:{self.password}"
        return f"{self.host}:{self.port}"

    def to_display_string(self) -> str:
        """Return human-readable proxy label for the device table."""
        if not self.host or not self.port:
            return ""
        base = f"{self.protocol}://{self.host}:{self.port}"
        if self.username:
            return f"{base} (auth)"
        return base

    def to_dict(self) -> dict[str, Any]:
        """Serialize proxy config to JSON-compatible dictionary."""
        return {
            "protocol": self.protocol,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "udp": self.udp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProxyConfig":
        """Deserialize proxy config from a dictionary."""
        protocol = str(data.get("protocol", "socks5")).strip().lower()
        if protocol not in SUPPORTED_PROTOCOLS:
            protocol = "socks5"
        return cls(
            protocol=protocol,
            host=str(data.get("host", "")).strip(),
            port=int(data.get("port", 0) or 0),
            username=str(data.get("username", "")).strip(),
            password=str(data.get("password", "")),
            udp=bool(data.get("udp", protocol == "socks5")),
        )


def _validate_host_and_port(host: str, port_raw: str) -> tuple[str, int]:
    """Validate proxy hostname/IP and port range (1..65535)."""
    clean_host = host.strip().strip("[]")
    if not clean_host or any(ch.isspace() for ch in clean_host):
        raise ValueError("Host/IP không hợp lệ.")
    try:
        port = int(port_raw.strip())
    except ValueError as exc:
        raise ValueError(f"Port không hợp lệ: '{port_raw}'") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"Port phải nằm trong khoảng 1–65535 (nhận được {port}).")
    return clean_host, port


def _split_host_port(host_port: str) -> tuple[str, int]:
    """Split 'host:port' (also tolerates bracketed IPv6 '[::1]:port')."""
    text = host_port.strip()
    if text.startswith("["):
        end_bracket = text.find("]")
        if end_bracket == -1 or end_bracket + 1 >= len(text) or text[end_bracket + 1] != ":":
            raise ValueError("Định dạng IPv6 phải là [host]:port.")
        return _validate_host_and_port(text[1:end_bracket], text[end_bracket + 2 :])

    if ":" not in text:
        raise ValueError("Thiếu cổng (port). Cần dạng host:port.")
    host, port_raw = text.rsplit(":", 1)
    return _validate_host_and_port(host, port_raw)


def parse_proxy_string(raw: str, default_protocol: str = "socks5") -> ProxyConfig:
    """Parse proxy strings in URL, user:pass@host:port, host:port, or host:port:user:pass formats."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Chuỗi proxy đang trống.")

    protocol = (default_protocol or "socks5").strip().lower()
    if protocol not in SUPPORTED_PROTOCOLS:
        raise ValueError(f"Giao thức không được hỗ trợ: '{protocol}'. Chỉ hỗ trợ socks5 hoặc http.")

    # 1. URL scheme: protocol://[user:pass@]host:port
    if "://" in text:
        scheme, rest = text.split("://", 1)
        scheme_norm = scheme.strip().lower()
        if scheme_norm in ("socks5h", "socks"):
            scheme_norm = "socks5"
        elif scheme_norm == "https":
            scheme_norm = "http"
        if scheme_norm not in SUPPORTED_PROTOCOLS:
            raise ValueError(f"Giao thức không được hỗ trợ: '{scheme}'.")
        protocol = scheme_norm
        rest = rest.split("/", 1)[0].strip()
        if "@" in rest:
            userinfo, host_port = rest.rsplit("@", 1)
            if ":" in userinfo:
                username, password = userinfo.split(":", 1)
            else:
                username, password = userinfo, ""
            host, port = _split_host_port(host_port)
            return ProxyConfig(
                protocol=protocol,
                host=host,
                port=port,
                username=username.strip(),
                password=password,
                udp=(protocol == "socks5"),
            )
        host, port = _split_host_port(rest)
        return ProxyConfig(
            protocol=protocol,
            host=host,
            port=port,
            udp=(protocol == "socks5"),
        )

    # 2. user:pass@host:port without scheme
    if "@" in text:
        userinfo, host_port = text.rsplit("@", 1)
        if ":" in userinfo:
            username, password = userinfo.split(":", 1)
        else:
            username, password = userinfo, ""
        host, port = _split_host_port(host_port)
        return ProxyConfig(
            protocol=protocol,
            host=host,
            port=port,
            username=username.strip(),
            password=password,
            udp=(protocol == "socks5"),
        )

    # 3. Colon-separated: host:port or host:port:username:password
    parts = text.split(":")
    if len(parts) == 2:
        host, port = _validate_host_and_port(parts[0], parts[1])
        return ProxyConfig(
            protocol=protocol,
            host=host,
            port=port,
            udp=(protocol == "socks5"),
        )
    if len(parts) >= 4:
        host, port = _validate_host_and_port(parts[0], parts[1])
        username = parts[2].strip()
        password = ":".join(parts[3:])
        return ProxyConfig(
            protocol=protocol,
            host=host,
            port=port,
            username=username,
            password=password,
            udp=(protocol == "socks5"),
        )

    raise ValueError(
        "Định dạng proxy không hợp lệ. Hỗ trợ: ip:port, ip:port:user:pass hoặc protocol://user:pass@ip:port."
    )


def _parse_csv_row(row: list[str], default_protocol: str) -> ProxyConfig | None:
    """Parse a single CSV row into ProxyConfig, or return None if it looks like a header/blank."""
    cells = [c.strip() for c in row]
    while cells and not cells[-1]:
        cells.pop()
    if not cells or all(not c for c in cells):
        return None

    first_lower = cells[0].lower()
    if first_lower in ("protocol", "type", "host", "ip", "server", "proxy"):
        return None
    if first_lower.startswith("#"):
        return None

    if len(cells) == 1:
        return parse_proxy_string(cells[0], default_protocol=default_protocol)

    if cells[0].lower() in ("socks5", "socks5h", "socks", "http", "https"):
        proto = "socks5" if cells[0].lower().startswith("socks") else "http"
        if len(cells) >= 3:
            host, port = _validate_host_and_port(cells[1], cells[2])
            username = cells[3] if len(cells) > 3 else ""
            password = cells[4] if len(cells) > 4 else ""
            return ProxyConfig(
                protocol=proto,
                host=host,
                port=port,
                username=username,
                password=password,
                udp=(proto == "socks5"),
            )

    host, port = _validate_host_and_port(cells[0], cells[1])
    username = cells[2] if len(cells) > 2 else ""
    password = cells[3] if len(cells) > 3 else ""
    return ProxyConfig(
        protocol=default_protocol,
        host=host,
        port=port,
        username=username,
        password=password,
        udp=(default_protocol == "socks5"),
    )


def parse_proxy_file(path: str, default_protocol: str = "socks5") -> list[ProxyConfig]:
    """Load proxies from a .txt or .csv file."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp: {path}")

    proxies: list[ProxyConfig] = []
    content = file_path.read_text(encoding="utf-8-sig")

    if file_path.suffix.lower() == ".csv":
        reader = csv.reader(content.splitlines())
        for line_no, row in enumerate(reader, start=1):
            try:
                parsed = _parse_csv_row(row, default_protocol=default_protocol)
            except ValueError as exc:
                raise ValueError(f"Dòng {line_no} CSV lỗi: {exc}") from exc
            if parsed is not None:
                proxies.append(parsed)
        return proxies

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            proxies.append(parse_proxy_string(line, default_protocol=default_protocol))
        except ValueError as exc:
            raise ValueError(f"Dòng {line_no} lỗi: {exc}") from exc
    return proxies
