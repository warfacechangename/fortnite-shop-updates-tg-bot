import html
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

API_URL = "https://fortnite-api.com/v2/shop?language=ru"
STATE_FILE = Path("state.json")
TELEGRAM_MAX_LEN = 3900
LOCAL_TZ = timezone(timedelta(hours=3))  # МСК / Волгоград (UTC+3)

# Если какие-то секции не нужны вообще (например {"Джем-треки"}), впишите сюда:
EXCLUDED_SECTIONS: set[str] = set()

ITEMS_PER_PAGE = 20
CARD_W = 340
CARD_H = 460
GAP = 20
PAD = 30
HEADER_H = 104

RARITY_COLORS = {
    "legendary": ((58, 38, 18), (235, 162, 54)),
    "epic": ((44, 24, 66), (177, 91, 226)),
    "rare": ((18, 42, 74), (59, 158, 255)),
    "uncommon": ((21, 51, 32), (96, 198, 89)),
    "common": ((34, 40, 52), (140, 150, 170)),
    "marvel": ((64, 18, 24), (220, 48, 56)),
    "dc": ((18, 32, 62), (74, 128, 224)),
    "starwars": ((20, 28, 46), (120, 170, 240)),
    "icon": ((14, 48, 56), (52, 208, 220)),
    "gaming": ((34, 24, 68), (132, 102, 245)),
    "shadow": ((32, 24, 46), (160, 115, 220)),
    "slurp": ((14, 52, 68), (64, 210, 255)),
    "frozen": ((22, 46, 68), (140, 215, 255)),
    "lava": ((62, 26, 16), (245, 110, 45)),
    "dark": ((44, 20, 56), (195, 85, 235)),
}

TYPE_EMOJI = {
    "outfit": "🧍",
    "backpack": "🎒",
    "pickaxe": "⛏️",
    "glider": "🪂",
    "emote": "💃",
    "wrap": "🎨",
    "loadingscreen": "🖼️",
    "music": "🎵",
    "shoes": "👟",
    "pet": "🐾",
    "sidekick": "🐾",
    "spray": "🖌️",
    "contrail": "✨",
    "banner": "🚩",
}


def esc(text: str) -> str:
    return html.escape(str(text), quote=False)


def fetch_shop() -> dict:
    headers = {"User-Agent": "FortniteShopTelegramBot/1.0"}
    last_err = None
    for attempt in range(1, 4):
        try:
            resp = requests.get(API_URL, headers=headers, timeout=25)
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("status") != 200 or "data" not in payload:
                raise RuntimeError(f"Некорректный ответ API: {payload}")
            return payload["data"]
        except Exception as exc:
            last_err = exc
            print(f"Попытка {attempt}/3 получения магазина не удалась: {exc}")
            time.sleep(3 * attempt)
    raise RuntimeError(f"Не удалось получить данные магазина: {last_err}")


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_state(shop_hash: str, shop_date: str, offer_ids: list[str]) -> None:
    state = {
        "hash": shop_hash,
        "date": shop_date,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "offer_ids": offer_ids,
    }
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def format_date(iso_str: str | None) -> str:
    if not iso_str:
        return datetime.now(LOCAL_TZ).strftime("%d.%m.%Y")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(LOCAL_TZ).strftime("%d.%m.%Y")
    except ValueError:
        return iso_str


def format_out_date(out_date_str: str | None) -> tuple[str, str]:
    """Возвращает (коротко для карточки, подробно для текста)."""
    if not out_date_str:
        return "Дата не указана", "дата не указана"
    try:
        dt_utc = datetime.fromisoformat(out_date_str.replace("Z", "+00:00"))
        if dt_utc.year >= 2099:
            return "Без даты", "дата не указана"
        dt_local = dt_utc.astimezone(LOCAL_TZ)
        if dt_local.minute == 59 and dt_local.second == 59:
            dt_local = dt_local + timedelta(seconds=1)
        return (
            f"До {dt_local.strftime('%d.%m (%H:%M МСК)')}",
            dt_local.strftime("%d.%m.%Y в %H:%M МСК"),
        )
    except ValueError:
        return "Дата не указана", "дата не указана"


def extract_entry_info(entry: dict) -> tuple[str, str]:
    bundle = entry.get("bundle")
    if isinstance(bundle, dict) and bundle.get("name"):
        total_items = sum(
            len(entry.get(key) or [])
            for key in ("brItems", "tracks", "instruments", "cars", "legoKits", "items")
        )
        suffix = f" ({total_items} предм.)" if total_items > 1 else ""
        return "📦", f"{bundle['name']}{suffix}"

    names: list[str] = []
    emoji = "🔹"

    br_items = entry.get("brItems") or entry.get("items") or []
    for idx, item in enumerate(br_items):
        name = item.get("name")
        if name:
            names.append(name)
        if idx == 0:
            item_type = ((item.get("type") or {}).get("value") or "").lower()
            emoji = TYPE_EMOJI.get(item_type, "🔹")

    for track in entry.get("tracks") or []:
        title = track.get("title") or "Трек"
        artist = track.get("artist") or ""
        names.append(f"{title} — {artist}".strip(" —"))
        if emoji == "🔹":
            emoji = "🎶"

    for inst in entry.get("instruments") or []:
        if inst.get("name"):
            names.append(inst["name"])
        if emoji == "🔹":
            emoji = "🎸"

    for car in entry.get("cars") or []:
        if car.get("name"):
            names.append(car["name"])
        if emoji == "🔹":
            emoji = "🏎️"

    for kit in entry.get("legoKits") or []:
        if kit.get("name"):
            names.append(kit["name"])
        if emoji == "🔹":
            emoji = "🧱"

    if names:
        unique_names = list(dict.fromkeys(names))
        if len(unique_names) > 3:
            display_name = " + ".join(unique_names[:3]) + f" (+ ещё {len(unique_names) - 3})"
        else:
            display_name = " + ".join(unique_names)
        return emoji, display_name

    return emoji, entry.get("devName") or "Неизвестный предмет"


def extract_image_url(entry: dict) -> str | None:
    bundle = entry.get("bundle")
    if isinstance(bundle, dict) and bundle.get("image"):
        return bundle["image"]

    nda = entry.get("newDisplayAsset") or {}
    for r_img in nda.get("renderImages") or []:
        if isinstance(r_img, dict):
            url = r_img.get("image") or r_img.get("url")
            if url:
                return url

    for mi in nda.get("materialInstances") or []:
        imgs = (mi or {}).get("images") or {}
        if imgs.get("OfferImage"):
            return imgs["OfferImage"]

    for item in entry.get("brItems") or entry.get("items") or []:
        imgs = item.get("images") or {}
        for key in ("featured", "icon", "smallIcon", "lego", "bean"):
            if imgs.get(key):
                return imgs[key]

    for track in entry.get("tracks") or []:
        if track.get("albumArt"):
            return track["albumArt"]

    for key in ("cars", "instruments", "legoKits"):
        for item in entry.get(key) or []:
            imgs = item.get("images") or {}
            for size_key in ("large", "wide", "small"):
                if imgs.get(size_key):
                    return imgs[size_key]

    for mi in nda.get("materialInstances") or []:
        imgs = (mi or {}).get("images") or {}
        for val in imgs.values():
            if isinstance(val, str) and val.startswith("http"):
                return val

    return None


def get_entry_colors(entry: dict) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    for item in entry.get("brItems") or entry.get("items") or []:
        series = ((item.get("series") or {}).get("value") or "").lower()
        for key, pair in RARITY_COLORS.items():
            if key in series:
                return pair
        rarity = ((item.get("rarity") or {}).get("value") or "").lower()
        if rarity in RARITY_COLORS:
            return RARITY_COLORS[rarity]

    if entry.get("bundle"):
        return (24, 38, 64), (92, 165, 255)
    if entry.get("cars"):
        return (40, 26, 48), (225, 110, 175)
    if entry.get("tracks"):
        return (20, 42, 48), (70, 205, 175)
    return (24, 31, 48), (82, 102, 138)


def find_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
            "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default(size=size)


def download_image(url: str | None) -> Image.Image | None:
    if not url:
        return None
    try:
        resp = requests.get(url, timeout=12)
        resp.raise_for_status()
        return Image.open(BytesIO(resp.content)).convert("RGBA")
    except Exception:
        return None


def wrap_text(
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    draw: ImageDraw.ImageDraw,
    max_lines: int = 2,
) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    truncated = False
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
                current = word
            else:
                trimmed = word
                while len(trimmed) > 1 and draw.textlength(trimmed + "…", font=font) > max_width:
                    trimmed = trimmed[:-1]
                lines.append(trimmed + "…")
                current = ""
            if len(lines) >= max_lines:
                truncated = True
                break
    if not truncated and current:
        if draw.textlength(current, font=font) > max_width:
            trimmed = current
            while len(trimmed) > 1 and draw.textlength(trimmed + "…", font=font) > max_width:
                trimmed = trimmed[:-1]
            lines.append(trimmed + "…")
        else:
            lines.append(current)
    elif truncated and lines:
        last = lines[-1].rstrip("…")
        while len(last) > 1 and draw.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines[:max_lines]


def draw_vbuck_coin(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    radius: int,
    font_v: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> None:
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        fill=(48, 184, 255),
        outline=(200, 244, 255),
        width=2,
    )
    bbox = draw.textbbox((0, 0), "V", font=font_v)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text(
        (cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]),
        "V",
        font=font_v,
        fill=(10, 22, 42),
    )


def render_shop_images(entries: list[dict], date_label: str) -> list[bytes]:
    if not entries:
        return []

    urls = [extract_image_url(e) for e in entries]
    with ThreadPoolExecutor(max_workers=8) as pool:
        downloaded = list(pool.map(download_image, urls))

    font_header = find_font(30, bold=True)
    font_sub = find_font(18, bold=False)
    font_title = find_font(19, bold=True)
    font_price = find_font(22, bold=True)
    font_old_price = find_font(17, bold=False)
    font_date = find_font(15, bold=False)
    font_badge = find_font(14, bold=True)
    font_v = find_font(14, bold=True)

    pages: list[bytes] = []
    total_pages = (len(entries) + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE

    for page_idx in range(total_pages):
        start = page_idx * ITEMS_PER_PAGE
        end = start + ITEMS_PER_PAGE
        page_entries = entries[start:end]
        page_imgs = downloaded[start:end]

        cols = min(len(page_entries), 4)
        rows = (len(page_entries) + cols - 1) // cols

        grid_w = cols * CARD_W + (cols - 1) * GAP
        canvas_w = max(grid_w + 2 * PAD, 780)
        canvas_h = HEADER_H + rows * CARD_H + (rows - 1) * GAP + PAD

        canvas = Image.new("RGB", (canvas_w, canvas_h), (11, 15, 25))
        draw = ImageDraw.Draw(canvas)

        # Заголовок картинки
        page_suffix = f"  •  Стр. {page_idx + 1}/{total_pages}" if total_pages > 1 else ""
        header_text = f"НОВИНКИ МАГАЗИНА FORTNITE  •  {date_label}{page_suffix}"
        draw.text((PAD, 24), header_text, font=font_header, fill=(245, 248, 255))
        sub_text = f"Новых позиций: {len(entries)}  •  Время удаления указано по МСК (UTC+3)"
        draw.text((PAD, 66), sub_text, font=font_sub, fill=(140, 175, 220))

        grid_offset_x = (canvas_w - grid_w) // 2

        for idx, (entry, item_img) in enumerate(zip(page_entries, page_imgs)):
            r = idx // cols
            c = idx % cols
            x = grid_offset_x + c * (CARD_W + GAP)
            y = HEADER_H + r * (CARD_H + GAP)

            bg_color, border_color = get_entry_colors(entry)

            # Карточка и нижняя подложка
            draw.rounded_rectangle((x, y, x + CARD_W, y + CARD_H), radius=18, fill=bg_color)
            draw.rounded_rectangle(
                (x, y + 300, x + CARD_W, y + CARD_H),
                radius=18,
                fill=(15, 20, 32),
            )
            draw.rectangle((x, y + 300, x + CARD_W, y + 320), fill=(15, 20, 32))
            draw.line((x + 2, y + 300, x + CARD_W - 2, y + 300), fill=border_color, width=2)
            draw.rounded_rectangle(
                (x, y, x + CARD_W, y + CARD_H),
                radius=18,
                outline=border_color,
                width=2,
            )

            # Картинка товара
            if item_img is not None:
                fitted = ImageOps.contain(item_img, (CARD_W - 24, 276), Image.Resampling.LANCZOS)
                px = x + (CARD_W - fitted.width) // 2
                py = y + 12 + (276 - fitted.height) // 2
                canvas.paste(fitted, (px, py), fitted)
            else:
                draw.text(
                    (x + CARD_W // 2 - 42, y + 140),
                    "Нет фото",
                    font=font_sub,
                    fill=(140, 150, 170),
                )

            final_price = entry.get("finalPrice", 0)
            regular_price = entry.get("regularPrice", final_price)

            # Бейдж скидки (левый верх)
            if regular_price > final_price > 0:
                pct = round((1 - final_price / regular_price) * 100)
                badge_txt = f"-{pct}%"
                bw = int(draw.textlength(badge_txt, font=font_badge)) + 16
                draw.rounded_rectangle(
                    (x + 10, y + 10, x + 10 + bw, y + 34),
                    radius=8,
                    fill=(220, 50, 65),
                )
                draw.text((x + 18, y + 14), badge_txt, font=font_badge, fill=(255, 255, 255))

            # Бейдж набора / баннера (правый верх)
            right_tag = None
            if entry.get("bundle"):
                right_tag = "НАБОР"
            elif (entry.get("banner") or {}).get("value"):
                right_tag = str(entry["banner"]["value"]).upper()
            if right_tag:
                if len(right_tag) > 16:
                    right_tag = right_tag[:15] + "…"
                bw = int(draw.textlength(right_tag, font=font_badge)) + 16
                bx1 = x + CARD_W - 10 - bw
                draw.rounded_rectangle(
                    (bx1, y + 10, x + CARD_W - 10, y + 34),
                    radius=8,
                    fill=(25, 34, 52),
                    outline=border_color,
                    width=1,
                )
                draw.text((bx1 + 8, y + 14), right_tag, font=font_badge, fill=(235, 242, 255))

            # Название
            _, title = extract_entry_info(entry)
            title_lines = wrap_text(title, font_title, CARD_W - 28, draw, max_lines=2)
            for li, line in enumerate(title_lines):
                draw.text((x + 14, y + 312 + li * 24), line, font=font_title, fill=(248, 250, 255))

            # Цена
            draw_vbuck_coin(draw, x + 25, y + 387, 11, font_v)
            if final_price > 0:
                price_txt = f"{final_price:,}".replace(",", " ")
            else:
                price_txt = "—"
            draw.text((x + 44, y + 374), price_txt, font=font_price, fill=(255, 255, 255))
            pw = int(draw.textlength(price_txt, font=font_price))

            if regular_price > final_price > 0:
                old_txt = f"{regular_price:,}".replace(",", " ")
                ox = x + 44 + pw + 10
                oy = y + 378
                draw.text((ox, oy), old_txt, font=font_old_price, fill=(145, 155, 175))
                ow = int(draw.textlength(old_txt, font=font_old_price))
                draw.line((ox - 2, oy + 10, ox + ow + 2, oy + 10), fill=(220, 75, 85), width=2)

            # Когда уберут
            short_out, _ = format_out_date(entry.get("outDate"))
            draw.text((x + 14, y + 422), short_out, font=font_date, fill=(125, 200, 255))

        buf = BytesIO()
        canvas.save(buf, format="JPEG", quality=92, optimize=True)
        pages.append(buf.getvalue())

    return pages


def format_entry_line(entry: dict) -> str:
    emoji, title = extract_entry_info(entry)

    final_price = entry.get("finalPrice", 0)
    regular_price = entry.get("regularPrice", final_price)

    if regular_price > final_price:
        price_str = f"<s>{regular_price}</s> <b>{final_price}</b> В-баксов"
    elif final_price > 0:
        price_str = f"<b>{final_price}</b> В-баксов"
    else:
        price_str = "Цена не указана"

    _, long_out = format_out_date(entry.get("outDate"))
    banner_val = (entry.get("banner") or {}).get("value")
    banner_str = f" <i>[{esc(banner_val)}]</i>" if banner_val else ""

    return f"🆕 {emoji} {esc(title)}{banner_str} — {price_str} <i>(уберут {esc(long_out)})</i>"


def build_text_messages(
    entries: list[dict], date_label: str, title_prefix: str = "🆕 <b>Новые предметы в магазине Fortnite"
) -> list[str]:
    sections: dict[str, list[str]] = defaultdict(list)
    for entry in entries:
        section_name = (entry.get("layout") or {}).get("name") or "Другое"
        if section_name in EXCLUDED_SECTIONS:
            continue
        sections[section_name].append(format_entry_line(entry))

    if not sections:
        return []

    total_shown = sum(len(v) for v in sections.values())
    blocks: list[str] = [f"{title_prefix} ({esc(date_label)})</b>\nДобавлено: <b>{total_shown}</b>"]

    for section_name, lines in sections.items():
        blocks.append(f"\n<b>📂 {esc(section_name)}</b>")
        blocks.extend(lines)

    messages: list[str] = []
    current_chunk: list[str] = []
    current_len = 0

    for line in blocks:
        line_len = len(line) + 1
        if current_chunk and current_len + line_len > TELEGRAM_MAX_LEN:
            messages.append("\n".join(current_chunk))
            current_chunk = [line.lstrip("\n")]
            current_len = len(current_chunk[0]) + 1
        else:
            current_chunk.append(line)
            current_len += line_len

    if current_chunk:
        messages.append("\n".join(current_chunk))

    return messages


def tg_post(
    session: requests.Session,
    token: str,
    method: str,
    data: dict,
    files: dict | None = None,
) -> None:
    url = f"https://api.telegram.org/bot{token}/{method}"
    for attempt in range(1, 6):
        try:
            resp = session.post(url, data=data, files=files, timeout=60)
        except requests.RequestException as exc:
            print(f"Сетевой сбой Telegram ({method}, попытка {attempt}/5): {exc}")
            session.close()
            time.sleep(2 * attempt)
            continue

        if resp.status_code == 429:
            retry_after = resp.json().get("parameters", {}).get("retry_after", 5)
            print(f"Rate limit Telegram, ждём {retry_after} сек...")
            time.sleep(retry_after + 1)
            continue

        if resp.status_code >= 500:
            print(f"Сервер Telegram вернул {resp.status_code} (попытка {attempt}/5)")
            time.sleep(2 * attempt)
            continue

        payload = resp.json()
        if not resp.ok or not payload.get("ok"):
            raise RuntimeError(f"Ошибка Telegram API ({method}): {payload}")
        return

    raise RuntimeError(f"Не удалось выполнить {method} после 5 попыток")


def send_shop_update(
    session: requests.Session,
    token: str,
    chat_id: str,
    images: list[bytes],
    text_messages: list[str],
    short_caption: str,
) -> None:
    # Если 1 картинка и весь текст влезает в подпись (<= 1024) — шлём одним постом
    if len(images) == 1 and len(text_messages) == 1 and len(text_messages[0]) <= 1024:
        tg_post(
            session,
            token,
            "sendPhoto",
            data={"chat_id": chat_id, "caption": text_messages[0], "parse_mode": "HTML"},
            files={"photo": ("shop.jpg", images[0], "image/jpeg")},
        )
        return

    if len(images) == 1:
        tg_post(
            session,
            token,
            "sendPhoto",
            data={"chat_id": chat_id, "caption": short_caption, "parse_mode": "HTML"},
            files={"photo": ("shop.jpg", images[0], "image/jpeg")},
        )
    elif len(images) > 1:
        for batch_start in range(0, len(images), 10):
            batch = images[batch_start : batch_start + 10]
            media = []
            files = {}
            for idx, img_bytes in enumerate(batch):
                field = f"photo_{idx}"
                item: dict[str, str] = {"type": "photo", "media": f"attach://{field}"}
                if batch_start == 0 and idx == 0:
                    item["caption"] = short_caption
                    item["parse_mode"] = "HTML"
                media.append(item)
                files[field] = (f"shop_{batch_start + idx}.jpg", img_bytes, "image/jpeg")

            tg_post(
                session,
                token,
                "sendMediaGroup",
                data={"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)},
                files=files,
            )
            time.sleep(1.0)

    for msg in text_messages:
        tg_post(
            session,
            token,
            "sendMessage",
            data={
                "chat_id": chat_id,
                "text": msg,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        time.sleep(1.0)


def filter_included(entries: list[dict]) -> list[dict]:
    return [
        e for e in entries
        if ((e.get("layout") or {}).get("name") or "Другое") not in EXCLUDED_SECTIONS
    ]


def main() -> int:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids_raw = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    run_mode = os.getenv("RUN_MODE", "only_new").strip().lower() or "only_new"

    if not bot_token or not chat_ids_raw:
        print("Ошибка: не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID", file=sys.stderr)
        return 1

    chat_ids = [cid.strip() for cid in chat_ids_raw.split(",") if cid.strip()]

    shop_data = fetch_shop()
    all_entries = shop_data.get("entries") or []
    if not all_entries:
        print("API вернул пустой список позиций, пропускаем запуск.")
        return 0

    shop_hash = shop_data.get("hash") or shop_data.get("date") or ""
    shop_date = shop_data.get("date") or ""
    date_label = format_date(shop_date)
    current_offer_ids = [
        entry.get("offerId") or f"idx_{idx}" for idx, entry in enumerate(all_entries)
    ]

    state = load_state()
    prev_offer_ids = set(state.get("offer_ids") or [])

    if run_mode == "test_12":
        pool = [e for e in filter_included(all_entries) if not e.get("tracks")]
        if not pool:
            pool = filter_included(all_entries)
        target_entries = pool[:12]
        title_prefix = "🧪 <b>Тест картинки магазина Fortnite"
    elif run_mode == "full":
        target_entries = filter_included(all_entries)
        title_prefix = "🛒 <b>Весь магазин Fortnite"
    else:
        if shop_hash and state.get("hash") == shop_hash:
            print(f"Без изменений (hash={shop_hash}).")
            return 0

        if prev_offer_ids:
            new_entries = [
                entry
                for idx, entry in enumerate(all_entries)
                if (entry.get("offerId") or f"idx_{idx}") not in prev_offer_ids
            ]
            target_entries = filter_included(new_entries)
            title_prefix = "🆕 <b>Новые предметы в магазине Fortnite"
        else:
            target_entries = filter_included(all_entries)
            title_prefix = "🛒 <b>Магазин Fortnite (первый запуск)"

    if not target_entries:
        print("Новых позиций не добавлено (только удаление/изменения). Обновляем state.json.")
        if run_mode != "test_12":
            save_state(shop_hash=shop_hash, shop_date=shop_date, offer_ids=current_offer_ids)
        return 0

    images = render_shop_images(target_entries, date_label=date_label)
    text_messages = build_text_messages(target_entries, date_label=date_label, title_prefix=title_prefix)
    short_caption = f"{title_prefix} ({esc(date_label)})</b>\nПозиций: <b>{len(target_entries)}</b>"

    with requests.Session() as tg_session:
        for chat_id in chat_ids:
            send_shop_update(
                tg_session,
                bot_token,
                chat_id,
                images=images,
                text_messages=text_messages,
                short_caption=short_caption,
            )

    if run_mode != "test_12":
        save_state(shop_hash=shop_hash, shop_date=shop_date, offer_ids=current_offer_ids)

    print(f"Готово! Режим={run_mode}, позиций={len(target_entries)}, картинок={len(images)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
