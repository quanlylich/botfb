import os
import sys
import json
import re
import time
import random
import hashlib
import requests
from urllib.parse import quote, urlparse, parse_qs
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

# Đảm bảo log tiếng Việt luôn in chuẩn UTF-8 trên Windows & Linux
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Lấy cấu hình bảo mật từ biến môi trường (GitHub Secrets hoặc run_bot.ps1)
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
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
    source_mode = escape_html(lead.get("source_mode", "Feed"))
    group_safe = escape_html(lead.get("group_name", "Nhóm Facebook"))
    posted_safe = escape_html(lead.get("posted_at") or lead.get("found_at") or "")
    msg = (
        f"🔥 <b>PHÁT HIỆN LEAD CHỤP ẢNH MỚI</b>\n"
        f"👥 <b>Nhóm:</b> {group_safe}\n"
        f"🕒 <b>Đăng lúc:</b> {posted_safe}\n"
        f"📍 <b>Khu vực:</b> {regions_safe}\n"
        f"⭐ <b>Điểm khớp:</b> {lead['score']}/100\n"
        f"🧭 <b>Chế độ quét:</b> {source_mode}\n"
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
    """Phân tích bài viết qua 4 lớp lọc. Trả về (kết_quả, lý_do_loại)."""
    text_lower = text.lower()

    # Lớp 4: Loại bỏ bài quảng cáo / seeding từ studio khác
    matched_neg = [neg for neg in cfg.get("negative_keywords", []) if neg.lower() in text_lower]
    if matched_neg:
        return None, f"Dính từ khóa loại trừ: {matched_neg[:3]}"

    # Lớp 1 & 2: Kiểm tra từ khóa Nhu cầu + Dịch vụ
    matched_intent = [kw for kw in cfg.get("intent_keywords", []) if kw.lower() in text_lower]
    matched_service = [kw for kw in cfg.get("service_keywords", []) if kw.lower() in text_lower]

    if not matched_intent and not matched_service:
        return None, "Thiếu cả từ khóa Nhu cầu (intent) và Dịch vụ (service)"
    if not matched_intent:
        return None, f"Thiếu từ khóa Nhu cầu (đã khớp dịch vụ: {matched_service[:3]})"
    if not matched_service:
        return None, f"Thiếu từ khóa Dịch vụ (đã khớp nhu cầu: {matched_intent[:3]})"

    # Lớp 3: Xác định khu vực
    detected_regions = []
    for region, keywords in cfg.get("locations", {}).items():
        if any(re.search(rf"(?<!\w){re.escape(kw.lower())}(?!\w)", text_lower) for kw in keywords):
            detected_regions.append(region)

    if not detected_regions:
        detected_regions = ["Chưa rõ khu vực"]

    target_regions = cfg.get("target_regions", [])
    if target_regions and not any(r in target_regions for r in detected_regions):
        return None, f"Sai khu vực (phát hiện: {detected_regions}, yêu cầu: {target_regions})"

    score = 60 + min(len(matched_intent) * 10, 20) + min(len(matched_service) * 10, 20)
    return {
        "regions": detected_regions,
        "keywords": list(dict.fromkeys(matched_intent + matched_service)),
        "score": min(score, 100),
    }, None


def expand_see_more(article):
    """Tự động nhấn nút 'Xem thêm' / 'See more' trong bài viết dài."""
    try:
        see_more = article.locator(
            'div[role="button"]:has-text("Xem thêm"), div[role="button"]:has-text("See more")'
        ).first
        if see_more.count() > 0 and see_more.is_visible(timeout=500):
            see_more.click(timeout=1500)
            time.sleep(0.4)
    except Exception:
        pass



def normalize_post_url(href, base_url):
    """Chuẩn hóa đường dẫn bài viết Facebook, giữ nguyên ID bài thay vì cắt mất query."""
    if not href:
        return None
    href = href.strip()
    if href in ("#", "/") or href.startswith("javascript:"):
        return None
    if href.startswith("/"):
        href = "https://www.facebook.com" + href

    parsed = urlparse(href)
    qs = parse_qs(parsed.query)
    path = parsed.path or ""

    # 1. Link chuẩn /posts/ hoặc /permalink/
    if "/posts/" in path or "/permalink/" in path:
        return f"https://www.facebook.com{path}"

    # 2. Link dạng ?multi_permalinks=123456 -> giữ nguyên hoặc đổi sang /permalink/123456/
    if "multi_permalinks" in qs and qs["multi_permalinks"]:
        post_id = qs["multi_permalinks"][0].split(",")[0].strip()
        if post_id:
            return f"{base_url.rstrip('/')}/permalink/{post_id}/"

    # 3. Link dạng story_fbid=...&id=...
    if "story_fbid" in qs and "id" in qs:
        return f"https://www.facebook.com/permalink.php?story_fbid={qs['story_fbid'][0]}&id={qs['id'][0]}"

    # 4. Link ảnh trong nhóm có chứa set=gm.<POST_ID> hoặc set=pcb.<POST_ID>
    if "set" in qs and qs["set"]:
        m = re.search(r"(?:gm|pcb)\.(\d+)", qs["set"][0])
        if m:
            return f"{base_url.rstrip('/')}/permalink/{m.group(1)}/"

    # 5. Link pfbid trực tiếp trong path
    if "pfbid" in path:
        return f"https://www.facebook.com{path}"

    return None


def extract_post_url(article, base_url):
    """
    Trích xuất link bài viết cụ thể từ khung article:
    1) Quét các thẻ <a> thuộc bài chính (bỏ qua bình luận lồng bên trong).
    2) Nếu Facebook chưa gắn href (lazy-load), tự động hover vào link thời gian đăng để Facebook sinh link thật.
    """
    js_find_links = """(el) => {
        const anchors = Array.from(el.querySelectorAll('a[href]'));
        const hrefs = [];
        for (const a of anchors) {
            const closestArt = a.closest('[role="article"]');
            if (closestArt && closestArt !== el) continue;
            if (a.closest('[aria-label*="Bình luận"], [aria-label*="Comment"]')) continue;
            const h = a.getAttribute('href') || '';
            if (h) hrefs.push(h);
        }
        return hrefs;
    }"""

    # Lần 1: Quét trực tiếp các href hiện có
    try:
        hrefs = article.evaluate(js_find_links)
        for h in hrefs:
            norm = normalize_post_url(h, base_url)
            if norm:
                return norm
    except Exception:
        pass

    # Lần 2: Hover vào link thời gian (VD: "7 giờ", "3 ngày", "15 phút", "Vừa xong") để kích hoạt Facebook gắn href thật
    try:
        time_links = article.locator(
            'a[role="link"]'
        ).all()
        time_pattern = re.compile(
            r"(\d+\s*(giờ|phút|ngày|tuần|tháng|h|m|d|w)|vừa xong|hôm qua|just now|yesterday|tháng\s+\d+)",
            re.IGNORECASE,
        )
        for tl in time_links[:8]:
            try:
                txt = (tl.inner_text(timeout=400) or "").strip()
                aria = (tl.get_attribute("aria-label", timeout=400) or "").strip()
                if time_pattern.search(txt) or time_pattern.search(aria):
                    tl.hover(timeout=1200)
                    time.sleep(0.3)
                    h = tl.get_attribute("href", timeout=800)
                    norm = normalize_post_url(h, base_url)
                    if norm:
                        return norm
            except Exception:
                continue

        # Quét lại toàn bộ href sau khi đã hover
        hrefs = article.evaluate(js_find_links)
        for h in hrefs:
            norm = normalize_post_url(h, base_url)
            if norm:
                return norm
    except Exception:
        pass

    return base_url



def extract_group_name(page, base_url):
    """Lấy tên nhóm Facebook hiện tại từ tiêu đề trang hoặc thẻ h1."""
    fallback_id = base_url.rstrip("/").split("/")[-1]
    fallback_name = f"Nhóm #{fallback_id}" if fallback_id else "Nhóm Facebook"
    try:
        name = page.evaluate(
            """() => {
                // Ưu tiên thẻ h1 là tên nhóm trong giao diện Facebook
                const h1s = Array.from(document.querySelectorAll('h1'));
                for (const h of h1s) {
                    const txt = (h.innerText || h.textContent || '').trim();
                    if (txt && txt.length >= 2 && txt.toLowerCase() !== 'facebook' && !txt.toLowerCase().includes('kết quả tìm kiếm')) {
                        return txt;
                    }
                }
                // Dự phòng: đọc link tên nhóm trên thanh tiêu đề phụ (trang Group Search)
                const groupLink = document.querySelector('a[href*="/groups/"] span');
                if (groupLink) {
                    const txt = (groupLink.innerText || '').trim();
                    if (txt && txt.length >= 3) return txt;
                }
                // Dự phòng: đọc document.title và cắt bỏ phần "| Facebook" hoặc "(1) "
                let title = (document.title || '').trim();
                title = title.replace(/^\(\d+\)\s*/, '');
                title = title.replace(/\s*\|\s*Facebook$/i, '').trim();
                if (title && title.toLowerCase() !== 'facebook' && !title.toLowerCase().includes('tìm kiếm')) {
                    return title;
                }
                return '';
            }"""
        )
        cleaned = " ".join((name or "").split()).strip()
        return cleaned if cleaned else fallback_name
    except Exception:
        return fallback_name


def parse_fb_time_to_vn_str(raw_time, now_dt):
    """
    Chuyển chuỗi thời gian Facebook (VD: '7 giờ', '15 phút', 'Hôm qua lúc 14:30',
    '5 tháng 12 lúc 10:20', '3 ngày', '2h') sang định dạng chuẩn 'YYYY-MM-DD HH:MM' để sắp xếp chính xác.
    """
    if not raw_time:
        return None
    s = " ".join(str(raw_time).lower().split()).strip()
    if not s:
        return None

    # Vừa xong / Just now
    if "vừa xong" in s or "just now" in s or "bây giờ" in s:
        return now_dt.strftime("%Y-%m-%d %H:%M")

    # Tách giờ:phút nếu có (VD: "lúc 14:30" hoặc "at 14:30")
    hm_match = re.search(r"(?:lúc|at)?\s*(\d{1,2}):(\d{2})", s)
    parsed_hour = int(hm_match.group(1)) if hm_match else None
    parsed_min = int(hm_match.group(2)) if hm_match else None

    # Hôm qua / Yesterday
    if "hôm qua" in s or "yesterday" in s:
        dt = now_dt - timedelta(days=1)
        if parsed_hour is not None and 0 <= parsed_hour <= 23 and 0 <= parsed_min <= 59:
            dt = dt.replace(hour=parsed_hour, minute=parsed_min)
        return dt.strftime("%Y-%m-%d %H:%M")

    # Tuyệt đối tiếng Việt: "5 tháng 12, 2026" hoặc "5 tháng 12 lúc 14:30" (kiểm tra TRƯỚC tương đối)
    vn_date = re.search(r"(\d{1,2})\s*tháng\s*(\d{1,2})(?:\s*,?\s*(\d{4}))?", s)
    if vn_date:
        day = int(vn_date.group(1))
        month = int(vn_date.group(2))
        year = int(vn_date.group(3)) if vn_date.group(3) else now_dt.year
        hour = parsed_hour if (parsed_hour is not None and 0 <= parsed_hour <= 23) else 0
        minute = parsed_min if (parsed_min is not None and 0 <= parsed_min <= 59) else 0
        try:
            dt = datetime(year, month, day, hour, minute, tzinfo=now_dt.tzinfo)
            if not vn_date.group(3) and dt > now_dt + timedelta(days=1):
                dt = dt.replace(year=year - 1)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass

    # Tuyệt đối dạng DD/MM/YYYY
    slash_date = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if slash_date:
        day, month, year = int(slash_date.group(1)), int(slash_date.group(2)), int(slash_date.group(3))
        hour = parsed_hour if (parsed_hour is not None and 0 <= parsed_hour <= 23) else 0
        minute = parsed_min if (parsed_min is not None and 0 <= parsed_min <= 59) else 0
        try:
            dt = datetime(year, month, day, hour, minute, tzinfo=now_dt.tzinfo)
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass

    # Tương đối: giây / phút / giờ / ngày / tuần / tháng
    rel_patterns = [
        (r"(\d+)\s*(?:giây|sec|s\b)", "seconds"),
        (r"(\d+)\s*(?:phút|min|m\b)", "minutes"),
        (r"(\d+)\s*(?:giờ|hr|h\b)", "hours"),
        (r"(\d+)\s*(?:ngày|day|d\b)", "days"),
        (r"(\d+)\s*(?:tuần|wk|w\b)", "weeks"),
        (r"(\d+)\s*(?:tháng|mo\b)", "months"),
    ]
    for pat, unit in rel_patterns:
        m = re.search(pat, s)
        if m:
            val = int(m.group(1))
            if unit == "seconds":
                dt = now_dt - timedelta(seconds=val)
            elif unit == "minutes":
                dt = now_dt - timedelta(minutes=val)
            elif unit == "hours":
                dt = now_dt - timedelta(hours=val)
            elif unit == "days":
                dt = now_dt - timedelta(days=val)
            elif unit == "weeks":
                dt = now_dt - timedelta(weeks=val)
            else:
                dt = now_dt - timedelta(days=val * 30)
            return dt.strftime("%Y-%m-%d %H:%M")

    return None


def extract_post_time(article, now_dt):
    """
    Trích xuất thời gian đăng bài từ khung article (chỉ đọc phần đầu bài viết chính, bỏ qua bình luận).
    Trả về tuple: (posted_at_iso_vn, posted_at_raw)
    """
    time_pattern = re.compile(
        r"(\d+\s*(?:giây|phút|giờ|ngày|tuần|tháng|h|m|d|w)\b|vừa xong|hôm qua|just now|yesterday|\d{1,2}\s*tháng\s*\d{1,2}|\d{1,2}/\d{1,2}/\d{4})",
        re.IGNORECASE,
    )
    try:
        candidates = article.evaluate(
            """(el) => {
                const out = [];
                const nodes = Array.from(el.querySelectorAll('a[role="link"], abbr, span[id]'));
                for (const n of nodes.slice(0, 25)) {
                    const closestArt = n.closest('[role="article"]');
                    if (closestArt && closestArt !== el) continue;
                    if (n.closest('[aria-label*="Bình luận"], [aria-label*="Comment"]')) continue;
                    const aria = (n.getAttribute('aria-label') || '').trim();
                    const txt = (n.innerText || n.textContent || '').trim();
                    if (aria && aria.length <= 60) out.push(aria);
                    if (txt && txt.length <= 40) out.push(txt);
                }
                return out;
            }"""
        )
        for cand in candidates:
            if time_pattern.search(cand):
                parsed = parse_fb_time_to_vn_str(cand, now_dt)
                if parsed:
                    return parsed, cand.strip()
    except Exception:
        pass

    return now_dt.strftime("%Y-%m-%d %H:%M"), ""


def extract_main_post_text(article):
    """
    Trích xuất nội dung bài viết chính trực tiếp từ DOM đang hiển thị (KHÔNG dùng detached clone.innerText),
    loại bỏ hoàn toàn phần bình luận bên dưới.
    Trả về dict: {is_comment, text, raw_preview, method}
    """
    try:
        result = article.evaluate(
            """(el) => {
                // 1. Bỏ qua nếu bản thân khung này là bình luận / phản hồi lồng bên trong
                const label = (el.getAttribute('aria-label') || '').toLowerCase();
                if (
                    label.startsWith('bình luận') ||
                    label.startsWith('comment') ||
                    label.startsWith('phản hồi') ||
                    label.startsWith('reply')
                ) {
                    return { is_comment: true, text: '', raw_preview: '', method: 'comment_node' };
                }

                // Kiểm tra xem thẻ này có nằm bên trong một article cha hay không
                if (el.parentElement && el.parentElement.closest('[role="article"]')) {
                    return { is_comment: true, text: '', raw_preview: '', method: 'nested_article' };
                }

                const rawLiveText = (el.innerText || el.textContent || '').trim();
                const rawPreview = rawLiveText.replace(/\\s+/g, ' ').slice(0, 120);

                // Cách 1: Đọc trực tiếp khối nội dung chuẩn trên DOM thật
                const msgNodes = el.querySelectorAll('[data-ad-preview="message"], [data-ad-comet-preview="message"]');
                if (msgNodes.length > 0) {
                    const parts = [];
                    msgNodes.forEach(n => {
                        const closestArt = n.closest('[role="article"]');
                        if (!closestArt || closestArt === el) {
                            const t = (n.innerText || n.textContent || '').trim();
                            if (t) parts.push(t);
                        }
                    });
                    if (parts.length > 0) {
                        return { is_comment: false, text: parts.join('\\n'), raw_preview: rawPreview, method: 'ad_preview' };
                    }
                }

                // Cách 2: Đọc các khối div[dir="auto"] trên DOM thật (hỗ trợ bài nền màu & Group Search)
                // Chỉ lấy các khối nằm TRƯỚC thanh nút Thích / Bình luận / Chia sẻ và không thuộc bình luận lồng
                const actionBtn = Array.from(el.querySelectorAll('[role="button"], span')).find(n => {
                    const txt = (n.innerText || '').trim();
                    return txt === 'Thích' || txt === 'Bình luận' || txt === 'Chia sẻ' || txt === 'Like' || txt === 'Comment' || txt === 'Share';
                });

                const autoNodes = el.querySelectorAll('div[dir="auto"]');
                const autoParts = [];
                autoNodes.forEach(n => {
                    const closestArt = n.closest('[role="article"]');
                    if (closestArt && closestArt !== el) return;
                    if (n.closest('form')) return;
                    if (n.closest('[aria-label*="Bình luận"], [aria-label*="Comment"], [aria-label*="Viết bình luận"], [aria-label*="Write a comment"]')) return;
                    if (actionBtn) {
                        const pos = n.compareDocumentPosition(actionBtn);
                        // Nếu n nằm sau actionBtn (không đứng trước actionBtn) thì bỏ qua
                        if (!(pos & Node.DOCUMENT_POSITION_FOLLOWING)) return;
                    }
                    const t = (n.innerText || n.textContent || '').trim();
                    if (t && t.length >= 2 && !autoParts.includes(t)) {
                        autoParts.push(t);
                    }
                });

                if (autoParts.length > 0) {
                    const joined = autoParts.join('\\n').trim();
                    if (joined.length >= 15) {
                        return { is_comment: false, text: joined, raw_preview: rawPreview, method: 'dir_auto' };
                    }
                }

                // Cách 3: Fallback đọc trực tiếp el.innerText trên DOM thật và cắt trước thanh hành động / bình luận
                const stopMarkers = [
                    '\\nThích\\n', '\\nBình luận\\n', '\\nChia sẻ\\n',
                    '\\nLike\\n', '\\nComment\\n', '\\nShare\\n',
                    '\\nXem thêm bình luận', '\\nView more comments',
                    '\\nPhù hợp nhất', '\\nMost relevant',
                    '\\nViết bình luận', '\\nWrite a comment',
                    '\\nTất cả cảm xúc:'
                ];
                let cutIdx = rawLiveText.length;
                for (const marker of stopMarkers) {
                    const idx = rawLiveText.indexOf(marker);
                    if (idx !== -1 && idx < cutIdx) {
                        cutIdx = idx;
                    }
                }
                const sliced = rawLiveText.slice(0, cutIdx).trim();
                return { is_comment: false, text: sliced, raw_preview: rawPreview, method: 'live_slice' };
            }"""
        )
        return result or {"is_comment": False, "text": "", "raw_preview": "", "method": "none"}
    except Exception as e:
        return {"is_comment": False, "text": "", "raw_preview": f"eval_error: {e}", "method": "error"}


def check_checkpoint(page):
    """Kiểm tra tài khoản có bị văng đăng nhập hoặc Checkpoint không."""
    if "login" in page.url or "checkpoint" in page.url:
        send_telegram_raw(
            "⚠️ <b>CẢNH BÁO BOT:</b> Cookie Facebook phụ đã hết hạn hoặc bị Checkpoint.\n"
            "Vui lòng xuất lại Cookie mới và cập nhật <code>fb_cookies.json</code> (hoặc <code>FB_COOKIES</code>)!"
        )
        print("[ERR] Phát hiện chuyển hướng sang Login/Checkpoint. Dừng phiên quét.")
        return True
    return False


def get_post_selector(page, is_search=False):
    """
    Chọn selector phù hợp nhất cho trang hiện tại:
    - Group Feed ưu tiên div[role="article"], fallback sang div[role="feed"] > div
    - Group Search kiểm tra cả div[role="article"] và div[role="feed"] > div (chọn bộ có nhiều khung hơn)
    """
    art_count = page.locator('div[role="article"]').count()
    feed_count = page.locator('div[role="feed"] > div').count()

    if is_search:
        if feed_count >= art_count and feed_count > 0:
            return 'div[role="feed"] > div'
        if art_count > 0:
            return 'div[role="article"]'
        # Fallback cuối cùng trên trang tìm kiếm
        return 'div[role="main"] div[role="article"], div[role="feed"] > div'
    else:
        if art_count > 0:
            return 'div[role="article"]'
        if feed_count > 0:
            return 'div[role="feed"] > div'
        return 'div[role="article"]'


def adaptive_scroll(page, target_posts, max_steps, delay_range, is_search=False):
    """Đợi tải khung bài viết và cuộn ngẫu nhiên theo nhịp người thật."""
    min_d, max_d = delay_range

    # Đợi trang Facebook render xong vùng feed hoặc article
    try:
        page.wait_for_selector('div[role="feed"], div[role="article"]', timeout=10000)
    except Exception:
        pass

    last_count = 0
    stagnant_rounds = 0

    for _ in range(1, max_steps + 1):
        selector = get_post_selector(page, is_search=is_search)
        cur_count = page.locator(selector).count()
        if cur_count >= target_posts:
            break

        delta_y = random.randint(950, 1750)
        page.mouse.wheel(0, delta_y)
        time.sleep(random.uniform(min_d, max_d))

        if random.random() < 0.2:
            page.mouse.wheel(0, -random.randint(120, 280))
            time.sleep(random.uniform(0.5, 1.1))

        selector = get_post_selector(page, is_search=is_search)
        new_count = page.locator(selector).count()
        if new_count <= last_count:
            stagnant_rounds += 1
            if stagnant_rounds >= 2:
                break
        else:
            stagnant_rounds = 0
        last_count = new_count

    final_selector = get_post_selector(page, is_search=is_search)
    return page.locator(final_selector).all(), final_selector


def process_articles(articles, selector_used, base_url, group_name, max_posts, cfg, seen_ids, leads, now_dt, vn_time, source_mode):
    """Phân tích danh sách khung bài viết, bỏ qua bình luận, lọc 4 lớp và in log đầy đủ kể cả bài rỗng."""
    found_here = 0
    checked_posts = 0
    skipped_comments = 0
    print(f"[INFO] [{source_mode}] Dùng selector `{selector_used}` -> Tìm thấy {len(articles)} khung, bắt đầu lọc tối đa {max_posts} bài chính...")

    for idx, article in enumerate(articles, start=1):
        if checked_posts >= max_posts:
            break
        try:
            expand_see_more(article)
            extracted = extract_main_post_text(article)

            if extracted.get("is_comment"):
                skipped_comments += 1
                continue

            text = (extracted.get("text") or "").strip()
            raw_preview = extracted.get("raw_preview", "")
            method = extracted.get("method", "unknown")

            if len(text) < 20:
                short_text = " ".join(text.split())[:80]
                print(
                    f"[SKIP-EMPTY] ({source_mode}) Khung #{idx} rỗng/ngắn ({len(text)} ký tự, mode={method}) "
                    f"| text=\"{short_text}\" | raw=\"{raw_preview}\""
                )
                continue

            checked_posts += 1
            short_preview = " ".join(text.split())[:110]

            # Trích xuất link gốc bài viết cụ thể (có hover chống lazy-load) & thời gian đăng
            clean_url = extract_post_url(article, base_url)
            posted_at, posted_at_raw = extract_post_time(article, now_dt)

            # Tạo ID chống trùng dựa trên link bài (ưu tiên) hoặc nội dung đầu
            if "/posts/" in clean_url or "/permalink/" in clean_url:
                post_id = hashlib.md5(clean_url.encode("utf-8")).hexdigest()
            else:
                post_id = hashlib.md5((clean_url + text[:100]).encode("utf-8")).hexdigest()

            if post_id in seen_ids:
                print(f"[SKIP] ({source_mode}) Đã quét trước đó | \"{short_preview}\"")
                continue

            analysis, reject_reason = analyze_post(text, cfg)
            if analysis:
                lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
                title = lines[0][:100] if lines else "Bài đăng Facebook"

                lead_data = {
                    "id": post_id,
                    "title": title,
                    "snippet": text[:800],
                    "url": clean_url,
                    "group_name": group_name,
                    "group_url": base_url,
                    "posted_at": posted_at,
                    "posted_at_raw": posted_at_raw,
                    "regions": analysis["regions"],
                    "keywords": analysis["keywords"],
                    "score": analysis["score"],
                    "source_mode": source_mode,
                    "found_at": vn_time,
                    "status": "Mới",
                }
                send_lead_alert(lead_data)
                leads.insert(0, lead_data)
                seen_ids.add(post_id)
                found_here += 1
                print(f"[NEW LEAD] ({source_mode}) {analysis['regions']} | {analysis['score']}đ | {clean_url}")
            else:
                print(f"[SKIP] ({source_mode}) [{method}] {reject_reason} | \"{short_preview}\"")
        except Exception as e:
            print(f"[WARN] ({source_mode}) Bỏ qua khung #{idx} do lỗi đọc DOM: {e}")
            continue

    if skipped_comments > 0:
        print(f"[INFO] [{source_mode}] Đã tự động bỏ qua {skipped_comments} khung bình luận lồng bên trong.")

    return found_here


def choose_scan_mode(scan_cfg, has_search_keywords):
    """Chọn ngẫu nhiên chế độ quét theo trọng số cấu hình trong config.json."""
    if not has_search_keywords:
        return "deep_scroll"

    weights_cfg = scan_cfg.get("mode_weights", {})
    modes = ["deep_scroll", "group_search", "hybrid"]
    weights = [
        max(0, int(weights_cfg.get("deep_scroll", 60))),
        max(0, int(weights_cfg.get("group_search", 25))),
        max(0, int(weights_cfg.get("hybrid", 15))),
    ]
    if sum(weights) <= 0:
        return "deep_scroll"
    return random.choices(modes, weights=weights, k=1)[0]


def run_feed_scan(page, base_url, max_posts, scroll_steps, delay_scroll, cfg, seen_ids, leads, now_dt, vn_time, label):
    target_url = base_url.rstrip("/") + "/?sorting_setting=CHRONOLOGICAL"
    print(f"[INFO] [{label}] Mở trang nhóm (mới nhất): {target_url}")
    page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
    time.sleep(random.uniform(3.5, 6.5))

    if check_checkpoint(page):
        return None

    group_name = extract_group_name(page, base_url)
    print(f"[INFO] [{label}] Tên nhóm: {group_name}")
    articles, selector_used = adaptive_scroll(page, max_posts, scroll_steps, delay_scroll, is_search=False)
    return process_articles(articles, selector_used, base_url, group_name, max_posts, cfg, seen_ids, leads, now_dt, vn_time, label)


def run_group_search_scan(page, base_url, search_keywords, kw_count, max_posts, scroll_steps, delay_scroll, cfg, seen_ids, leads, now_dt, vn_time, known_group_name=None):
    chosen_kws = random.sample(search_keywords, k=min(kw_count, len(search_keywords)))
    total_found = 0

    for kw in chosen_kws:
        search_url = f"{base_url.rstrip('/')}/search/?q={quote(kw)}"
        label = f"Group Search: '{kw}'"
        print(f"[INFO] [{label}] Tìm kiếm nội bộ: {search_url}")
        page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
        time.sleep(random.uniform(4.0, 7.0))

        if check_checkpoint(page):
            return None

        group_name = known_group_name or extract_group_name(page, base_url)
        articles, selector_used = adaptive_scroll(page, max_posts, scroll_steps, delay_scroll, is_search=True)
        found = process_articles(articles, selector_used, base_url, group_name, max_posts, cfg, seen_ids, leads, now_dt, vn_time, label)
        total_found += found

        if len(chosen_kws) > 1:
            time.sleep(random.uniform(3.0, 6.0))

    return total_found


def scrape_groups():
    cfg = load_json(CONFIG_FILE, {})
    group_urls = [u for u in cfg.get("group_urls", []) if "THAY_LINK_NHOM" not in u]
    if not group_urls:
        print("[WARN] Bạn chưa điền link nhóm Facebook thật vào config.json.")
        return

    cookies = parse_cookies(FB_COOKIES_RAW)
    if not cookies:
        print("[ERR] Chưa cấu hình FB_COOKIES hợp lệ.")
        return

    scan_cfg = cfg.get("scan_settings", {})
    if scan_cfg.get("shuffle_groups", True):
        random.shuffle(group_urls)

    search_keywords = [k.strip() for k in cfg.get("search_keywords", []) if k.strip()]
    max_posts = int(cfg.get("max_posts_per_group", 16))
    max_saved = int(cfg.get("max_saved_leads", 500))

    deep_min = int(scan_cfg.get("deep_scroll_min_steps", 4))
    deep_max = int(scan_cfg.get("deep_scroll_max_steps", 7))
    hybrid_steps = int(scan_cfg.get("hybrid_scroll_steps", 2))
    search_steps = int(scan_cfg.get("search_scroll_steps", 3))
    kw_per_run = int(scan_cfg.get("search_keywords_per_run", 1))
    delay_groups = scan_cfg.get("delay_between_groups_sec", [5, 11])
    delay_scroll = scan_cfg.get("delay_between_scrolls_sec", [1.8, 3.6])

    seen_ids = set(load_json(SEEN_FILE, []))
    leads = load_json(LEADS_FILE, [])
    new_count = 0
    now_dt = datetime.now(timezone(timedelta(hours=7)))
    vn_time = now_dt.strftime("%Y-%m-%d %H:%M")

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

        for idx, base_url in enumerate(group_urls, start=1):
            mode = choose_scan_mode(scan_cfg, bool(search_keywords))
            print(f"[INFO] --- Nhóm {idx}/{len(group_urls)} | Chế độ Random: {mode.upper()} ---")

            try:
                if mode == "deep_scroll":
                    steps = random.randint(deep_min, max(deep_min, deep_max))
                    res = run_feed_scan(
                        page, base_url, max_posts, steps, delay_scroll,
                        cfg, seen_ids, leads, now_dt, vn_time, f"Deep Scroll ({steps} nhịp)"
                    )
                    if res is None:
                        browser.close()
                        return
                    new_count += res

                elif mode == "group_search":
                    res = run_group_search_scan(
                        page, base_url, search_keywords, kw_per_run, max_posts,
                        search_steps, delay_scroll, cfg, seen_ids, leads, now_dt, vn_time
                    )
                    if res is None:
                        browser.close()
                        return
                    new_count += res

                else:  # hybrid: cuộn nhẹ trang chủ + tìm kiếm 1 từ khóa nội bộ
                    res_feed = run_feed_scan(
                        page, base_url, max(6, max_posts // 2), hybrid_steps, delay_scroll,
                        cfg, seen_ids, leads, now_dt, vn_time, f"Hybrid Feed ({hybrid_steps} nhịp)"
                    )
                    if res_feed is None:
                        browser.close()
                        return
                    new_count += res_feed

                    time.sleep(random.uniform(2.5, 5.0))

                    res_search = run_group_search_scan(
                        page, base_url, search_keywords, 1, max(8, max_posts // 2),
                        search_steps, delay_scroll, cfg, seen_ids, leads, now_dt, vn_time
                    )
                    if res_search is None:
                        browser.close()
                        return
                    new_count += res_search

                if idx < len(group_urls):
                    sleep_sec = random.uniform(delay_groups[0], delay_groups[1])
                    time.sleep(sleep_sec)

            except Exception as e:
                print(f"[ERR] Lỗi khi quét {base_url} (chế độ {mode}): {e}")

        browser.close()

    if new_count > 0:
        save_json(SEEN_FILE, list(seen_ids))
        save_json(LEADS_FILE, leads[:max_saved])
        print(f"[DONE] Đã tìm thấy và thông báo {new_count} lead mới.")
    else:
        print("[DONE] Không có bài viết mới phù hợp.")


if __name__ == "__main__":
    scrape_groups()
