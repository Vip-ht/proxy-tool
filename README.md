# ADB Proxy Manager (Box for Root / Mihomo)

Ứng dụng desktop chạy trên **Windows** (Python + Tkinter) giúp quản lý và gán **Transparent Proxy (`tproxy`)** hàng loạt cho các thiết bị **Android đã Root** (quy mô **20–40 thiết bị** kết nối đồng thời qua ADB) sử dụng module **`box_for_magisk` (Box for Root)** với nhân **Mihomo**. Lưu lượng được định tuyến trong suốt nên không hiện biểu tượng VPN trên thanh trạng thái.

---

## Giao diện ứng dụng

![Giao diện ADB Proxy Manager](assets/screenshot.png)

---

## Tính năng chính

- **Quản lý thiết bị ADB đa luồng:**
  - Nút **Tải lại danh sách** quét song song toàn bộ thiết bị kết nối, hiển thị `Serial`, `Tên máy`, trạng thái **Root** (Magisk / KernelSU / APatch), kết nối Wi-Fi/Mạng, trạng thái **Module / Core**, **`settings.ini`**, dịch vụ, proxy đang gán và IP thực tế.
  - Hỗ trợ chọn nhiều thiết bị, menu chuột phải, double-click để cấu hình nhanh và tùy chỉnh số luồng chạy song song.
- **Cài đặt tự động module `box_for_magisk` không cần bấm phím cứng:**
  - Tự động tạo bản `.zip` tạm để vá `customize.sh` (chuẩn LF), bỏ qua toàn bộ các bước chờ nhấn nút Tăng/Giảm âm lượng (`getevent`), không chỉnh sửa file `.zip` gốc.
  - Tự động tải từ GitHub Release (chống giới hạn API), cache trên PC và đẩy **1 lần dùng chung** cho mọi thiết bị cùng kiến trúc CPU (`arm64`, `armv7`, `x86_64`, `x86`) đối với nhân **Mihomo** (bắt buộc) và **curl tĩnh** (khuyên dùng).
  - Hỗ trợ chọn file `.zip` hoặc binary `mihomo` cục bộ và tùy chọn tự khởi động lại sau khi cài.
- **Kiểm tra & sửa `settings.ini` chỉ với 1 bấm:**
  - Kiểm tra 6 tham số cốt lõi trong `/data/adb/box/settings.ini` (`bin_name="clash"`, `xclash_option="mihomo"`, `network_mode="tproxy"`, `tproxy_port="9898"`, `redir_port="9797"`, `ipv6="false"`) và kiểm tra định dạng xuống dòng LF/CRLF thực tế trên thiết bị.
  - Cho phép tự động chuẩn hóa về đúng cấu hình mà vẫn giữ nguyên các cài đặt mạng LAN/tùy chỉnh khác.
- **Pop-up `Config Proxy` trực quan:**
  - Chọn giao thức (`socks5` / `http`).
  - Ô **Nhập nhanh** dạng `ip(host):port:username:password` (hỗ trợ dán clipboard, `ip:port` hoặc `protocol://user:pass@ip:port`) **đồng bộ 2 chiều theo thời gian thực** với các ô nhập từng mục (`Host / IP`, `Port`, `Username`, `Password` kèm nút ẩn/hiện).
  - Tùy chọn bật UDP (SOCKS5), tự chuẩn hóa `settings.ini` và xác minh IP đầu ra sau khi bật.
- **Gán hàng loạt & lưu cấu hình:**
  - Hỗ trợ **Gán hàng loạt (TXT/CSV)** ánh xạ 1-1 với danh sách thiết bị đã chọn và tự lưu mapping `Serial <-> Proxy` vào `data/state.json`.
- **Điều khiển & chẩn đoán nhanh:**
  - **Tắt Proxy:** dọn sạch luật `iptables` và dừng dịch vụ `box_for_magisk` (tự bỏ qua thông báo giả `Failed to check BOX user group...` khi dịch vụ đã dừng sẵn).
  - **Kiểm tra IP:** ưu tiên `curl` gốc Android (`/system/bin/curl`) và `busybox wget` để tránh lỗi DNS của bản `curl` tĩnh glibc khi thiếu `/etc/resolv.conf`.
  - **Kiểm tra Proxy (PC):** kiểm tra kết nối TCP sống/chết của các proxy đã gán trực tiếp từ máy tính Windows trước khi triển khai, kèm đọc lỗi chi tiết từ `clash.log` nếu timeout.
  - **Lọc ứng dụng:** chỉnh sửa nhanh `/data/adb/box/package.list.cfg` (`blacklist` hoặc `whitelist`).

---

## Yêu cầu môi trường

- **Hệ điều hành:** Windows 10 / 11
- **Python:** 3.10 trở lên (có sẵn `tkinter`)
- **ADB:** Android Platform Tools (`adb.exe` đã thêm vào `PATH` hoặc đặt tại `C:\platform-tools\adb.exe`)
- **Thiết bị Android:** Đã Root (Magisk / KernelSU / APatch) và bật USB Debugging

---

## Cài đặt & Sử dụng nhanh

1. **Cài đặt thư viện Python:**
   ```powershell
   pip install -r requirements.txt
   ```

2. **Chạy ứng dụng:**
   - Double-click tệp `run.bat`, hoặc chạy trong PowerShell/CMD:
     ```powershell
     python run.py
     ```

3. **Quy trình 4 bước cơ bản:**
   1. Bấm **Tải lại danh sách** để quét thiết bị và kiểm tra trạng thái Root / Wi-Fi.
   2. (Nếu máy chưa cài module) Chọn thiết bị → bấm **Cài đặt Module** → chọn hoặc tải `box_for_magisk` → bấm **Bắt đầu cài đặt** (khởi động lại máy nếu cài lần đầu).
   3. Bấm **Kiểm tra settings.ini** để xác nhận hoặc tự động chuẩn hóa cấu hình về `tproxy` / `mihomo`.
   4. Bấm **Config Proxy** (cho 1 hoặc nhiều máy) hoặc **Gán hàng loạt (TXT/CSV)** để đẩy `config.yaml`, khởi chạy dịch vụ và xác minh IP đầu ra.

---

## Định dạng danh sách Proxy hỗ trợ

Ứng dụng chấp nhận tệp `.txt` (bỏ qua dòng trống và dòng bắt đầu bằng `#`) hoặc `.csv`:

```text
# Định dạng IP:Port (không xác thực)
203.0.113.10:1080

# Định dạng IP:Port:Username:Password
203.0.113.10:1080:testuser:testpass

# Định dạng URL đầy đủ (có giao thức)
socks5://testuser:testpass@203.0.113.10:1080
http://testuser:testpass@198.51.100.25:8080
```

Định dạng `.csv`:
```csv
protocol,host,port,username,password
socks5,203.0.113.10,1080,testuser,testpass
http,198.51.100.25,8080,testuser,testpass
```

---

## Cấu trúc thư mục

```text
proxy-tool/
├── adb_manager.py       # Giao tiếp ADB/root an toàn, cài module tự động, cache binary & lifecycle Mihomo
├── config_generator.py  # Sinh config.yaml (LF), kiểm tra/vá settings.ini & package.list.cfg
├── proxy_parser.py      # Model & parser đa định dạng proxy (.txt / .csv)
├── state_store.py       # Lưu trữ ánh xạ Serial <-> Proxy và tùy chọn ứng dụng (local JSON)
├── main_ui.py           # Giao diện desktop Windows (Tkinter) và các hộp thoại
├── run.py               # Entry point Python
├── run.bat              # Launcher double-click cho Windows
├── requirements.txt     # Thư viện phụ thuộc (PyYAML, requests)
├── tests/
│   └── test_core.py     # Unit tests cho parser, generator, state store và ADB helpers
├── assets/
│   └── screenshot.png   # Ảnh chụp giao diện ứng dụng
├── .gitignore
└── README.md
```

---

## Chạy Unit Tests

```powershell
python -m unittest discover -s tests -v
```

---
