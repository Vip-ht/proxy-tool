"""Unit tests for proxy_parser, config_generator, state_store, and adb_manager."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import yaml

from adb_manager import (
    AdbManager,
    normalize_android_arch,
    parse_adb_devices_output,
    prepare_silent_module_zip,
)
from config_generator import (
    REQUIRED_SETTINGS_INI,
    generate_clash_config,
    generate_package_list_cfg,
    inspect_settings_ini,
    parse_clash_config_proxy,
    parse_package_list_cfg,
    patch_settings_ini,
)
from proxy_parser import ProxyConfig, parse_proxy_file, parse_proxy_string
from state_store import StateStore


class TestProxyParser(unittest.TestCase):
    def test_host_port(self) -> None:
        p = parse_proxy_string("203.0.113.10:35041")
        self.assertEqual(p.protocol, "socks5")
        self.assertEqual(p.host, "203.0.113.10")
        self.assertEqual(p.port, 35041)
        self.assertEqual(p.username, "")
        self.assertEqual(p.password, "")
        self.assertTrue(p.udp)

    def test_host_port_user_pass_with_colon_in_password(self) -> None:
        p = parse_proxy_string("203.0.113.10:35041:user1:pa:ss:123", default_protocol="http")
        self.assertEqual(p.protocol, "http")
        self.assertEqual(p.host, "203.0.113.10")
        self.assertEqual(p.port, 35041)
        self.assertEqual(p.username, "user1")
        self.assertEqual(p.password, "pa:ss:123")
        self.assertFalse(p.udp)

    def test_url_format(self) -> None:
        p = parse_proxy_string("socks5://testuser:p@ss:123@203.0.113.10:35041")
        self.assertEqual(p.protocol, "socks5")
        self.assertEqual(p.host, "203.0.113.10")
        self.assertEqual(p.port, 35041)
        self.assertEqual(p.username, "testuser")
        self.assertEqual(p.password, "p@ss:123")

    def test_invalid_inputs(self) -> None:
        for bad in ["", "1.2.3.4", "1.2.3.4:abc", "1.2.3.4:70000", "ftp://1.2.3.4:21"]:
            with self.assertRaises(ValueError):
                parse_proxy_string(bad)

    def test_parse_txt_and_csv_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = Path(tmp) / "proxies.txt"
            txt_path.write_text(
                "# comment\n\n10.0.0.1:1080\nhttp://u:p@10.0.0.2:8080\n",
                encoding="utf-8",
            )
            txt_res = parse_proxy_file(str(txt_path))
            self.assertEqual(len(txt_res), 2)
            self.assertEqual(txt_res[0].host, "10.0.0.1")
            self.assertEqual(txt_res[1].protocol, "http")

            csv_path = Path(tmp) / "proxies.csv"
            csv_path.write_text(
                "protocol,host,port,username,password\n"
                "socks5,1.2.3.4,1080,u1,p1\n"
                "5.6.7.8,8888,u2,p2\n",
                encoding="utf-8",
            )
            csv_res = parse_proxy_file(str(csv_path))
            self.assertEqual(len(csv_res), 2)
            self.assertEqual(csv_res[0].username, "u1")
            self.assertEqual(csv_res[1].host, "5.6.7.8")
            self.assertEqual(csv_res[1].port, 8888)


class TestConfigGenerator(unittest.TestCase):
    def test_generate_and_parse_clash_config(self) -> None:
        proxy = ProxyConfig(
            protocol="socks5",
            host="203.0.113.10",
            port=35041,
            username="user1",
            password='p"a:s#1',
            udp=True,
        )
        yaml_text = generate_clash_config(proxy)
        self.assertNotIn("\r\n", yaml_text)
        parsed_doc = yaml.safe_load(yaml_text)
        self.assertEqual(parsed_doc["tproxy-port"], 9898)
        self.assertEqual(parsed_doc["proxies"][0]["password"], 'p"a:s#1')

        roundtrip = parse_clash_config_proxy(yaml_text)
        self.assertIsNotNone(roundtrip)
        assert roundtrip is not None
        self.assertEqual(roundtrip, proxy)

    def test_no_auth_omits_username_password(self) -> None:
        proxy = ProxyConfig(protocol="http", host="8.8.4.4", port=3128, udp=False)
        yaml_text = generate_clash_config(proxy)
        parsed_doc = yaml.safe_load(yaml_text)
        entry = parsed_doc["proxies"][0]
        self.assertNotIn("username", entry)
        self.assertNotIn("password", entry)
        self.assertNotIn("udp", entry)

    def test_inspect_and_patch_settings_ini(self) -> None:
        raw = (
            "#!/system/bin/sh\r\n"
            "# keep comment\r\n"
            'bin_name="sing-box"\r\n'
            'network_mode="tun"\r\n'
            'tproxy_port="9898"\r\n'
            'intranet=(192.168.0.0/16 10.0.0.0/8)\r\n'
        )
        rep = inspect_settings_ini(raw)
        self.assertFalse(rep["all_ok"])
        self.assertTrue(rep["has_crlf"])
        self.assertIn("bin_name", rep["mismatched"])
        self.assertIn("ipv6", rep["missing"])

        patched = patch_settings_ini(raw)
        self.assertNotIn("\r", patched)
        self.assertIn("# keep comment", patched)
        self.assertIn("intranet=(192.168.0.0/16 10.0.0.0/8)", patched)

        rep2 = inspect_settings_ini(patched)
        self.assertTrue(rep2["all_ok"])
        for k, v in REQUIRED_SETTINGS_INI.items():
            self.assertEqual(rep2["items"][k]["actual"], v)

    def test_package_list_cfg_roundtrip(self) -> None:
        cfg = generate_package_list_cfg("whitelist", ["com.android.chrome", "0:com.termux"])
        self.assertNotIn("\r", cfg)
        mode, pkgs = parse_package_list_cfg(cfg)
        self.assertEqual(mode, "whitelist")
        self.assertEqual(pkgs, ["com.android.chrome", "0:com.termux"])


class TestStateStoreAndAdbParsing(unittest.TestCase):
    def test_state_store_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "state.json"
            store = StateStore(store_path)
            proxy = ProxyConfig(protocol="socks5", host="1.2.3.4", port=1080, username="u", password="p")
            store.set_device_proxy("SER123", proxy)
            store.set_setting("last_module_zip", "C:/mods/box.zip")

            reloaded = StateStore(store_path)
            self.assertEqual(reloaded.get_device_proxy("SER123"), proxy)
            self.assertEqual(reloaded.get_setting("last_module_zip"), "C:/mods/box.zip")

    def test_parse_adb_devices_with_daomaix_header(self) -> None:
        sample = (
            "List of devices attached // DaoMaiX [ total: 2 | usb: 2 ] //\n"
            "DEVICE0123456789       device product:starlteks model:SM_G960N device:starlteks transport_id:11\n"
            "emulator-5554          offline\n"
            "192.168.1.50:5555      unauthorized\n"
        )
        devs = parse_adb_devices_output(sample)
        self.assertEqual(len(devs), 3)
        self.assertEqual(devs[0].serial, "DEVICE0123456789")
        self.assertEqual(devs[0].model, "SM G960N")
        self.assertEqual(devs[1].adb_state, "offline")
        self.assertEqual(devs[2].adb_state, "unauthorized")

    def test_stop_proxy_tolerates_benign_box_user_group_error(self) -> None:
        mgr = AdbManager()
        benign_out = (
            "[Error]: Failed to check BOX user group. Please ensure clash kernel is started.\n"
            "Cleaning up iptables transparent proxy rules done.\n"
        )
        with patch.object(mgr, "run_root_script", return_value=(1, benign_out, "")), \
             patch.object(mgr, "is_proxy_running", return_value=False):
            ok, msg = mgr.stop_proxy("SER123")
        self.assertTrue(ok, msg)

    def test_normalize_android_arch(self) -> None:
        self.assertEqual(normalize_android_arch("arm64-v8a"), "arm64")
        self.assertEqual(normalize_android_arch("aarch64"), "arm64")
        self.assertEqual(normalize_android_arch("armeabi-v7a"), "armv7")
        self.assertEqual(normalize_android_arch("armv7l"), "armv7")
        self.assertEqual(normalize_android_arch("x86_64"), "x86_64")
        self.assertEqual(normalize_android_arch("i686"), "x86")
        with self.assertRaises(ValueError):
            normalize_android_arch("mips64")

    def test_prepare_silent_module_zip_patches_customize_sh(self) -> None:
        customize = (
            "#!/system/bin/sh\r\n"
            "apply_mirror() { echo hi; }\r\n"
            "apply_mirror\r\n"
            "timeout 1 getevent -cl >/dev/null\r\n"
            "find_bin\r\n"
            "apply_ini\r\n"
            "echo done\r\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "box.zip"
            with zipfile.ZipFile(src, "w") as zf:
                zf.writestr("customize.sh", customize)
                zf.writestr("module.prop", "id=box_for_root\n")
                zf.writestr("box/settings.ini", 'bin_name="clash"\n')

            orig_bytes = src.read_bytes()
            patched_path, was_patched = prepare_silent_module_zip(src)
            try:
                self.assertTrue(was_patched)
                self.assertNotEqual(patched_path, src)
                self.assertEqual(src.read_bytes(), orig_bytes)
                with zipfile.ZipFile(patched_path, "r") as zf:
                    self.assertEqual(zf.read("module.prop"), b"id=box_for_root\n")
                    self.assertEqual(zf.read("box/settings.ini"), b'bin_name="clash"\n')
                    patched_sh = zf.read("customize.sh").decode("utf-8")
                    self.assertNotIn("\r", patched_sh)
                    lines = [ln.strip() for ln in patched_sh.splitlines()]
                    self.assertNotIn("apply_mirror", lines)
                    self.assertNotIn("find_bin", lines)
                    self.assertNotIn("apply_ini", lines)
                    self.assertFalse(any(ln.startswith("timeout 1 getevent") for ln in lines))
                    self.assertIn("use_ghproxy", patched_sh)
            finally:
                patched_path.unlink(missing_ok=True)

    def test_prepare_silent_module_zip_skips_non_interactive_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "plain.zip"
            with zipfile.ZipFile(src, "w") as zf:
                zf.writestr("customize.sh", "#!/system/bin/sh\necho ok\n")
            res_path, was_patched = prepare_silent_module_zip(src)
            self.assertFalse(was_patched)
            self.assertEqual(res_path, src)

    def test_install_magisk_module_silent_with_mihomo_and_curl(self) -> None:
        mgr = AdbManager()
        with tempfile.TemporaryDirectory() as tmp:
            mod_zip = Path(tmp) / "box_for_root.zip"
            with zipfile.ZipFile(mod_zip, "w") as zf:
                zf.writestr(
                    "customize.sh",
                    "#!/system/bin/sh\napply_mirror\ntimeout 1 getevent -cl\nfind_bin\napply_ini\n",
                )
            mihomo_bin = Path(tmp) / "mihomo"
            mihomo_bin.write_bytes(b"\x7fELF" + b"\x00" * 16)
            curl_bin = Path(tmp) / "curl"
            curl_bin.write_bytes(b"\x7fELF" + b"\x00" * 16)

            pushed_hints: list[str] = []

            def fake_push(serial: str, local_path: str | Path, filename_hint: str = "box_tmp", timeout: int = 60) -> str:
                pushed_hints.append(filename_hint)
                if filename_hint == "box_for_root.zip":
                    with zipfile.ZipFile(local_path, "r") as zf:
                        sh = zf.read("customize.sh").decode("utf-8")
                        assert "\nfind_bin\n" not in sh
                return f"/data/local/tmp/{filename_hint}"

            logs: list[str] = []
            with patch.object(mgr, "push_file_to_temp", side_effect=fake_push), \
                 patch.object(mgr, "run_root_script", return_value=(0, "OK", "")), \
                 patch.object(mgr, "get_device_arch", return_value="arm64"), \
                 patch.object(mgr, "fix_settings_ini", return_value=(True, "settings.ini OK", {"all_ok": True})) as mock_fix:
                ok, msg = mgr.install_magisk_module(
                    "SER123",
                    str(mod_zip),
                    reboot=False,
                    log_cb=logs.append,
                    silent_mode=True,
                    install_mihomo=True,
                    install_curl=True,
                    mihomo_local_path=str(mihomo_bin),
                    curl_local_path=str(curl_bin),
                    ensure_settings=True,
                )

            self.assertTrue(ok, msg)
            self.assertEqual(pushed_hints, ["box_for_root.zip", "mihomo", "curl"])
            mock_fix.assert_called_once_with("SER123")
            self.assertIn("mihomo", msg)
            self.assertIn("curl", msg)
            self.assertIn("settings.ini chuẩn", msg)

    def test_check_external_ip_prefers_native_curl(self) -> None:
        mgr = AdbManager()
        captured: dict[str, str] = {}

        def fake_root(serial: str, script: str, timeout: int = 30) -> tuple[int, str, str]:
            captured["script"] = script
            return (0, "198.51.100.25\n", "")

        with patch.object(mgr, "run_root_script", side_effect=fake_root):
            ok, ip = mgr.check_external_ip("SER123")

        self.assertTrue(ok)
        self.assertEqual(ip, "198.51.100.25")
        script = captured["script"]
        self.assertLess(script.index("/system/bin/curl"), script.index("/data/adb/box/bin/curl"))
        self.assertLess(script.index("busybox wget"), script.index("/data/adb/box/bin/curl"))

    def test_get_last_clash_error_extracts_timeout(self) -> None:
        mgr = AdbManager()
        sample_log = (
            'time="2026-12-19T20:46:38+07:00" level=warning '
            'msg="[TCP] dial PROXY (match Match/) 192.0.2.10:47058 --> 198.51.100.1:443 '
            'error: 192.0.2.50:34473 connect error: dial tcp 192.0.2.50:34473: i/o timeout"\n'
            'time="2026-12-19T20:46:56+07:00" level=warning msg="Mihomo shutting down"\n'
        )
        with patch.object(mgr, "run_root_script", return_value=(0, sample_log, "")):
            err = mgr.get_last_clash_error("SER123")
        self.assertIn("192.0.2.50:34473", err)
        self.assertIn("i/o timeout", err)
        self.assertNotIn("Mihomo shutting down", err)

    def test_check_proxy_tcp_unreachable(self) -> None:
        proxy = ProxyConfig(protocol="socks5", host="127.0.0.1", port=1)
        with patch("adb_manager.socket.create_connection", side_effect=TimeoutError("timed out")):
            ok, msg = AdbManager.check_proxy_tcp(proxy, timeout=0.5)
        self.assertFalse(ok)
        self.assertIn("timed out", msg)


if __name__ == "__main__":
    unittest.main()
