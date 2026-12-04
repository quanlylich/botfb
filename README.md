# Wedding Lead Hunter CRM (0 đồng trên GitHub)

Hệ thống tự động săn bài đăng tìm thợ chụp ảnh phóng sự cưới trên các hội nhóm Facebook (công khai & nhóm kín), lọc theo khu vực không cần AI, gửi thông báo tức thì qua Telegram và hiển thị trên giao diện CRM Dark Mode chạy bằng GitHub Pages.

## Cấu trúc thư mục

```text
wedding-lead-hunter/
├── .github/workflows/hunt-leads.yml  # Lịch chạy tự động mỗi 20 phút (7h-23h VN)
├── docs/
│   ├── index.html                    # Giao diện Web CRM (GitHub Pages)
│   └── leads.json                    # Dữ liệu lead tự động cập nhật
├── data/
│   └── seen_ids.json                 # Lưu bài đã quét để chống báo trùng
├── config.json                       # Danh sách Group, khu vực & từ khóa lọc
├── scraper.py                        # Bot Playwright quét Facebook + gửi Telegram
└── requirements.txt                  # Thư viện Python
```

## Hướng dẫn cài đặt (5 bước)

### Bước 1: Tạo Repository và đẩy code lên GitHub
1. Tạo một repository mới trên GitHub (khuyên dùng **Private** nếu muốn giấu danh sách lead, hoặc **Public** để không giới hạn phút chạy Actions).
2. Upload toàn bộ các file và thư mục trong gói này lên nhánh `main` (đảm bảo giữ nguyên thư mục ẩn `.github/workflows/hunt-leads.yml`).

### Bước 2: Cấu hình danh sách nhóm & khu vực
Mở file `config.json` trực tiếp trên GitHub và chỉnh sửa:
- `group_urls`: Thay bằng đường link các nhóm cưới hỏi Facebook mà tài khoản phụ đã tham gia.
- `target_regions`: Điền các tỉnh thành muốn nhận thông báo (ví dụ `["Hải Phòng", "Hà Nội"]`, để `[]` nếu muốn nhận tất cả).

### Bước 3: Thêm 3 khóa bảo mật (GitHub Secrets)
Vào **Settings → Secrets and variables → Actions → New repository secret**, thêm đủ 3 biến:
1. `TELEGRAM_TOKEN`: Lấy từ `@BotFather` trên Telegram (`/newbot`).
2. `TELEGRAM_CHAT_ID`: Lấy từ `@userinfobot` (nhắn tin cho bot để lấy ID cá nhân hoặc ID nhóm).
3. `FB_COOKIES`: Đăng nhập **tài khoản Facebook phụ** trên Chrome → dùng tiện ích **Cookie-Editor** → chọn **Export → Export as JSON** → dán toàn bộ vào đây. *(Sau khi xuất xong, chỉ đóng tab trình duyệt, KHÔNG bấm Đăng xuất)*.

### Bước 4: Bật Website CRM trên GitHub Pages
1. Vào **Settings → Pages**.
2. Mục **Build and deployment → Branch**, chọn `main` và thư mục `/docs` → bấm **Save**.
3. Sau 1 phút, truy cập link web CRM tại `https://<ten-github>.github.io/<ten-repo>/`.

### Bước 5: Chạy thử lần đầu
Vào tab **Actions → Wedding Lead Hunter (Playwright) → Run workflow** để chạy thử ngay lập tức và kiểm tra log.
