import html
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

API_URL = "https://fortnite-api.com/v2/shop?language=ru"
STATE_FILE = Path("state.json")
TELEGRAM_MAX_LEN = 3900

# Если какие-то секции не нужны (например, {"Джем-треки"}), впишите их сюда:
EXCLUDED_SECTIONS: set[str] = set()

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
        return datetime.now(timezone.utc).strftime("%d.%m.%Y")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%d.%m.%Y")
    except ValueError:
        return iso_str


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


def format_entry_line(entry: dict, is_new: bool) -> str:
    emoji, title = extract_entry_info(entry)

    final_price = entry.get("finalPrice", 0)
    regular_price = entry.get("regularPrice", final_price)

    if regular_price > final_price:
        price_str = f"<s>{regular_price}</s> <b>{final_price}</b> В-баксов"
    elif final_price > 0:
        price_str = f"<b>{final_price}</b> В-баксов"
    else:
        price_str = "Цена не указана"

    banner_val = (entry.get("banner") or {}).get("value")
    banner_str = f" <i>[{esc(banner_val)}]</i>" if banner_val else ""
    new_prefix = "🆕 " if is_new else ""

    return f"{new_prefix}{emoji} {esc(title)}{banner_str} — {price_str}"


def build_messages(
    shop_data: dict,
    prev_offer_ids: set[str],
    entries_override: list[dict] | None = None,
    is_midday_update: bool = False,
) -> list[str]:
    all_entries = shop_data.get("entries") or []
    target_entries = entries_override if entries_override is not None else all_entries
    date_label = format_date(shop_data.get("date"))

    sections: dict[str, list[str]] = defaultdict(list)
    new_count = 0

    for idx, entry in enumerate(target_entries):
        section_name = (entry.get("layout") or {}).get("name") or "Другое"
        if section_name in EXCLUDED_SECTIONS:
            continue

        offer_id = entry.get("offerId") or f"idx_{idx}"
        is_new = is_midday_update or (bool(prev_offer_ids) and offer_id not in prev_offer_ids)
        if is_new:
            new_count += 1

        sections[section_name].append(format_entry_line(entry, is_new=is_new))

    if not sections:
        return []

    if is_midday_update:
        shown_count = sum(len(v) for v in sections.values())
        header_parts = [
            f"⚡ <b>Внезапное обновление магазина Fortnite ({esc(date_label)})</b>",
            f"Добавлено позиций: <b>{shown_count}</b>",
        ]
    else:
        header_parts = [f"🛒 <b>Магазин предметов Fortnite ({esc(date_label)})</b>"]
        stats = f"Всего позиций: <b>{len(all_entries)}</b>"
        if prev_offer_ids:
            stats += f" | Новых: <b>{new_count}</b>"
        header_parts.append(stats)

    blocks: list[str] = ["\n".join(header_parts)]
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


def send_telegram_message(
    session: requests.Session, token: str, chat_id: str, text: str
) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    for attempt in range(1, 6):
        try:
            resp = session.post(url, json=payload, timeout=25)
        except requests.RequestException as exc:
            print(f"Сетевой сбой Telegram (попытка {attempt}/5): {exc}")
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

        data = resp.json()
        if not resp.ok or not data.get("ok"):
            raise RuntimeError(f"Ошибка Telegram API: {data}")
        return

    raise RuntimeError("Не удалось отправить сообщение после 5 попыток")


def main() -> int:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids_raw = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    force_send = os.getenv("FORCE_SEND", "false").lower() == "true"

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
    current_offer_ids = [
        entry.get("offerId") or f"idx_{idx}" for idx, entry in enumerate(all_entries)
    ]

    state = load_state()
    if not force_send and shop_hash and state.get("hash") == shop_hash:
        print(f"Без изменений (hash={shop_hash}).")
        return 0

    prev_offer_ids = set(state.get("offer_ids") or [])
    prev_day = (state.get("date") or "")[:10]
    curr_day = shop_date[:10]

    # Если дата та же, но hash изменился — значит это внезапный дозалив среди дня
    if not force_send and prev_day and curr_day == prev_day and prev_offer_ids:
        added_entries = [
            entry
            for idx, entry in enumerate(all_entries)
            if (entry.get("offerId") or f"idx_{idx}") not in prev_offer_ids
        ]
        if added_entries:
            messages = build_messages(
                shop_data,
                prev_offer_ids,
                entries_override=added_entries,
                is_midday_update=True,
            )
        else:
            print("Магазин скорректирован без добавления новых позиций. Обновляем state.json.")
            save_state(shop_hash=shop_hash, shop_date=shop_date, offer_ids=current_offer_ids)
            return 0
    else:
        messages = build_messages(shop_data, prev_offer_ids)

    if messages:
        with requests.Session() as tg_session:
            for chat_id in chat_ids:
                for msg in messages:
                    send_telegram_message(tg_session, bot_token, chat_id, msg)
                    time.sleep(1.0)
        print(f"Отправлено сообщений: {len(messages)} (получателей: {len(chat_ids)}).")
    else:
        print("Нет позиций для отправки после фильтрации секций.")

    save_state(shop_hash=shop_hash, shop_date=shop_date, offer_ids=current_offer_ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
