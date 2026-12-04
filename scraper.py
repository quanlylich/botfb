import os
import json
import re
import time
import random
import hashlib
import requests
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

# Lấy cấu hình bảo mật từ biến môi trường (GitHub Secrets)
TELEGRAM_TOKEN = os.environ.get("9177678251:AAEgvKcOBpLPO9QeakHiSQQOIj-0rMSicjo
", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("1785059696", "").strip()
FB_COOKIES_RAW = os.environ.get("FB_COOKIES", "[]").strip()

CONFIG_FILE = "config.json"
SEEN_FILE = "data/seen_ids.json"
LEADS_FILE = "docs/leads.json"


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    dir_name = os.path.dirname(path)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def escape_html(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def send_telegram_raw(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARN] Thiếu TELEGRAM_TOKEN hoặc TELEGRAM_CHAT_ID, bỏ qua gửi Telegram.")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        res = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
            timeout=15,
        )
        if res.status_code != 200:
            print(f"[WARN] Telegram trả về lỗi {res.status_code}: {res.text}")
    except Exception as e:
        print(f"[ERR] Không gửi được Telegram: {e}")


def send_lead_alert(lead):
    snippet_safe = escape_html(lead["snippet"][:450])
    regions_safe = escape_html(", ".join(lead["regions"]))
    keywords_safe = escape_html(", ".join(lead["keywords"]))
    msg = (
        f"🔥 <b>PHÁT HIỆN LEAD PHÓNG SỰ CƯỚI MỚI</b>\n"
        f"📍 <b>Khu vực:</b> {regions_safe}\n"
        f"⭐ <b>Điểm khớp:</b> {lead['score']}/100\n"
        f"🏷 <b>Từ khóa:</b> {keywords_safe}\n\n"
        f"📝 <b>Nội dung:</b>\n{snippet_safe}...\n\n"
        f"🔗 <a href=\"{lead['url']}\">Mở bài viết Facebook ngay</a>"
    )
    send_telegram_raw(msg)


def parse_cookies(raw_json):
    """Chuẩn hóa Cookie xuất từ tiện ích Cookie-Editor sang định dạng Playwright."""
    try:
        cookies = json.loads(raw_json)
    except Exception as e:
        print(f"[ERR] Lỗi đọc JSON FB_COOKIES: {e}")
        return []

    valid_cookies = []
    same_site_map = {"no_restriction": "None", "lax": "Lax", "strict": "Strict"}
    for c in cookies:
        if "name" not in c or "value" not in c or "domain" not in c:
            continue
        cookie = {
            "name": c["name"],
            "value": c["value"],
            "domain": c["domain"],
            "path": c.get("path", "/"),
            "secure": bool(c.get("secure", True)),
            "httpOnly": bool(c.get("httpOnly", False)),
            "sameSite": same_site_map.get(str(c.get("sameSite", "")).lower(), "Lax"),
        }
        if c.get("expirationDate"):
            cookie["expires"] = int(c["expirationDate"])
        valid_cookies.append(cookie)
    return valid_cookies


def analyze_post(text, cfg):
    text_lower = text.lower()

    # Lớp 4: Loại bỏ bài quảng cáo / seeding từ studio khác
    if any(neg.lower() in text_lower for neg in cfg.get("negative_keywords", [])):
        return None

    # Lớp 1 & 2: Kiểm tra từ khóa Nhu cầu + Dịch vụ
    matched_intent = [kw for kw in cfg.get("intent_keywords", []) if kw.lower() in text_lower]
    matched_service = [kw for kw in cfg.get("service_keywords", []) if kw.lower() in text_lower]

    if not matched_intent or not matched_service:
        return None

    # Lớp 3: Xác định khu vực
    detected_regions = []
    for region, keywords in cfg.get("locations", {}).items():
        if any(re.search(rf"(?<!\w){re.escape(kw.lower())}(?!\w)", text_lower) for kw in keywords):
            detected_regions.append(region)

    if not detected_regions:
        detected_regions = ["Chưa rõ khu vực"]

    target_regions = cfg.get("target_regions", [])
    if target_regions and not any(r in target_regions for r in detected_regions):
        return None

    score = 60 + min(len(matched_intent) * 10, 20) + min(len(matched_service) * 10, 20)
    return {
        "regions": detected_regions,
        "keywords": list(dict.fromkeys(matched_intent + matched_service)),
        "score": min(score, 100),
    }


def expand_see_more(article):
    """Tự động nhấn nút 'Xem thêm' / 'See more' trong bài viết dài."""
    try:
        see_more = article.locator('div[role="button"]:has-text("Xem thêm"), div[role="button"]:has-text("See more")').first
        if see_more.count() > 0 and see_more.is_visible(timeout=500):
            see_more.click(timeout=1500)
            time.sleep(0.5)
    except Exception:
        pass


def scrape_groups():
    cfg = load_json(CONFIG_FILE, {})
    group_urls = [u for u in cfg.get("group_urls", []) if "THAY_LINK_NHOM" not in u]
    if not group_urls:
        print("[WARN] Bạn chưa điền link nhóm Facebook thật vào config.json.")
        return

    cookies = parse_cookies(FB_COOKIES_RAW)
    if not cookies:
        print("[ERR] Chưa cấu hình FB_COOKIES hợp lệ trong GitHub Secrets.")
        return

    seen_ids = set(load_json(SEEN_FILE, []))
    leads = load_json(LEADS_FILE, [])
    new_count = 0
    max_posts = int(cfg.get("max_posts_per_group", 12))
    max_saved = int(cfg.get("max_saved_leads", 500))
    vn_time = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            viewport={"width": 1366, "height": 900},
            locale="vi-VN",
        )
        context.add_cookies(cookies)
        page = context.new_page()

        for base_url in group_urls:
            target_url = base_url.rstrip("/") + "/?sorting_setting=CHRONOLOGICAL"
            print(f"[INFO] Đang quét: {target_url}")

            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                time.sleep(random.uniform(4, 7))

                # Kiểm tra phiên đăng nhập / Checkpoint
                if "login" in page.url or "checkpoint" in page.url:
                    send_telegram_raw(
                        "⚠️ <b>CẢNH BÁO BOT:</b> Cookie Facebook phụ đã hết hạn hoặc bị Checkpoint.\n"
                        "Vui lòng xuất lại Cookie mới và cập nhật <code>FB_COOKIES</code> trên GitHub Secrets!"
                    )
                    browser.close()
                    return

                # Cuộn nhẹ để tải các bài đăng mới nhất
                for _ in range(2):
                    page.mouse.wheel(0, random.randint(900, 1500))
                    time.sleep(random.uniform(2, 4))

                articles = page.locator('div[role="article"]').all()
                print(f"[INFO] Tìm thấy {len(articles)} khung bài viết, đang kiểm tra {min(len(articles), max_posts)} bài đầu...")

                for article in articles[:max_posts]:
                    try:
                        expand_see_more(article)
                        text = article.inner_text(timeout=3000).strip()
                        if len(text) < 25:
                            continue

                        # Trích xuất link gốc bài viết
                        link_el = article.locator('a[href*="/posts/"], a[href*="/permalink/"]').first
                        href = link_el.get_attribute("href", timeout=1500) if link_el.count() > 0 else base_url
                        clean_url = href.split("?")[0] if href else base_url
                        if clean_url.startswith("/"):
                            clean_url = "https://www.facebook.com" + clean_url

                        post_id = hashlib.md5((clean_url + text[:80]).encode("utf-8")).hexdigest()
                        if post_id in seen_ids:
                            continue

                        analysis = analyze_post(text, cfg)
                        if analysis:
                            lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
                            title = lines[0][:100] if lines else "Bài đăng Facebook"

                            lead_data = {
                                "id": post_id,
                                "title": title,
                                "snippet": text[:800],
                                "url": clean_url,
                                "regions": analysis["regions"],
                                "keywords": analysis["keywords"],
                                "score": analysis["score"],
                                "found_at": vn_time,
                                "status": "Mới",
                            }
                            send_lead_alert(lead_data)
                            leads.insert(0, lead_data)
                            seen_ids.add(post_id)
                            new_count += 1
                            print(f"[NEW LEAD] {analysis['regions']} | {analysis['score']}đ | {clean_url}")
                    except Exception:
                        continue

                time.sleep(random.uniform(5, 10))
            except Exception as e:
                print(f"[ERR] Lỗi khi quét {target_url}: {e}")

        browser.close()

    if new_count > 0:
        save_json(SEEN_FILE, list(seen_ids))
        save_json(LEADS_FILE, leads[:max_saved])
        print(f"[DONE] Đã tìm thấy và thông báo {new_count} lead mới.")
    else:
        print("[DONE] Không có bài viết mới phù hợp.")


if __name__ == "__main__":
    scrape_groups()
