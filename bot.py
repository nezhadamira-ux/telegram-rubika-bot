# -*- coding: utf-8 -*-
"""Forward new, keyword-matched Telegram RSS image posts to a Rubika channel.

Rubika's documented Bot API does not expose a native multi-image album method.
To give a similar visual result, this script combines each pair of images into
one side-by-side JPEG, sends each pair image, then posts the caption once.
"""

from __future__ import annotations

import getpass
import io
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps, UnidentifiedImageError

# ---- Settings -------------------------------------------------------------
TELEGRAM_PAGE_URL = "https://t.me/s/DDELi"
RSS_URLS = (
    "https://rsshub.app/telegram/channel/DDELi",
    "https://rsshub.rssforever.com/telegram/channel/DDELi",
)
RUBIKA_CHAT_ID = "c0Ck5qG0b437ea509a02e7ae042b5709"
RUBIKA_API = "https://botapi.rubika.ir/v3/{token}/{method}"
POLL_SECONDS = 60
KEYWORD_RE = re.compile(r"(?<![A-Za-z0-9_])(girl|boy|set)(?![A-Za-z0-9_])", re.IGNORECASE)
MAX_IMAGE_DOWNLOAD = 18 * 1024 * 1024
STATE_FILE = Path(__file__).with_name("telegram_to_rubika_state.json")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (compatible; ChannelImageBridge/1.0)"})


class BridgeError(RuntimeError):
    pass


def rubika_call(token: str, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call the public Rubika Bot API v3 and validate its status field."""
    url = RUBIKA_API.format(token=token, method=method)
    response = SESSION.post(url, json=payload or {}, timeout=40)
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError as exc:
        raise BridgeError(f"پاسخ روبیکا برای {method} قابل‌خواندن نیست.") from exc

    if not isinstance(body, dict) or body.get("status") != "OK":
        status = body.get("status", "پاسخ نامشخص") if isinstance(body, dict) else "پاسخ نامشخص"
        detail = body.get("status_det", "") if isinstance(body, dict) else ""
        raise BridgeError(f"خطای روبیکا در {method}: {status} {detail}".strip())
    data = body.get("data") or {}
    if not isinstance(data, dict):
        raise BridgeError(f"ساختار پاسخ {method} از روبیکا غیرمنتظره است.")
    return data


def upload_and_send_image(token: str, image_bytes: bytes, filename: str) -> None:
    """Upload one JPEG with requestSendFile, then send it with sendFile."""
    upload_data = rubika_call(token, "requestSendFile", {"type": "Image"})
    upload_url = upload_data.get("upload_url")
    if not upload_url:
        raise BridgeError("روبیکا آدرس آپلود عکس را برنگرداند.")

    upload_response = SESSION.post(
        upload_url,
        files={"file": (filename, io.BytesIO(image_bytes), "image/jpeg")},
        timeout=90,
    )
    upload_response.raise_for_status()
    try:
        upload_body = upload_response.json()
    except ValueError as exc:
        raise BridgeError("پاسخ آپلود عکس از روبیکا قابل‌خواندن نیست.") from exc

    # The documented upload response contains file_id. Accept either
    # top-level or data.file_id to tolerate both response wrappers.
    file_id = upload_body.get("file_id")
    if not file_id and isinstance(upload_body.get("data"), dict):
        file_id = upload_body["data"].get("file_id")
    if not file_id:
        raise BridgeError(f"روبیکا پس از آپلود، file_id نداد: {upload_body}")

    rubika_call(token, "sendFile", {"chat_id": RUBIKA_CHAT_ID, "file_id": file_id, "type": "Image"})


def download_image(url: str) -> Image.Image:
    """Download an image URL and return a safe, orientation-corrected PIL image."""
    response = SESSION.get(url, timeout=45, stream=True, headers={"Referer": "https://t.me/"})
    response.raise_for_status()

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_IMAGE_DOWNLOAD:
            raise BridgeError("یکی از عکس‌ها از حد مجاز دانلود (۱۸ مگابایت) بزرگ‌تر است.")
        chunks.append(chunk)

    try:
        img = Image.open(io.BytesIO(b"".join(chunks)))
        img.load()
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        return img
    except (UnidentifiedImageError, OSError) as exc:
        raise BridgeError("یکی از نشانی‌ها تصویر قابل‌خواندن برنگرداند.") from exc


def make_jpeg(image: Image.Image, max_size: tuple[int, int] = (1600, 1600)) -> bytes:
    """Convert one image to a compressed JPEG within a safe size."""
    image = image.copy()
    image.thumbnail(max_size, Image.Resampling.LANCZOS)
    if image.mode == "RGBA":
        bg = Image.new("RGB", image.size, "white")
        bg.paste(image, mask=image.getchannel("A"))
        image = bg
    else:
        image = image.convert("RGB")
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90, optimize=True)
    return output.getvalue()


def make_pair_jpeg(first: Image.Image, second: Image.Image) -> bytes:
    """Create a side-by-side pair image resembling a two-photo album tile."""
    tile_w = 900
    tile_h = 900
    gap = 8
    canvas = Image.new("RGB", (tile_w * 2 + gap, tile_h), "white")

    for index, source in enumerate((first, second)):
        img = source.copy()
        if img.mode == "RGBA":
            bg = Image.new("RGB", img.size, "white")
            bg.paste(img, mask=img.getchannel("A"))
            img = bg
        else:
            img = img.convert("RGB")
        img = ImageOps.contain(img, (tile_w, tile_h), Image.Resampling.LANCZOS)
        x = index * (tile_w + gap) + (tile_w - img.width) // 2
        y = (tile_h - img.height) // 2
        canvas.paste(img, (x, y))

    output = io.BytesIO()
    canvas.save(output, format="JPEG", quality=90, optimize=True)
    return output.getvalue()


def item_caption_and_images(item: ET.Element) -> tuple[str, list[str]]:
    """Extract the Telegram message caption and image URLs from one RSS item."""
    description = item.findtext("description") or ""
    title = item.findtext("title") or ""
    soup = BeautifulSoup(description, "html.parser")

    caption_node = soup.select_one(".tgme_widget_message_text")
    caption = caption_node.get_text(" ", strip=True) if caption_node else title.strip()

    image_urls: list[str] = []
    for node in soup.find_all("img"):
        src = node.get("src") or node.get("data-src")
        if src:
            absolute = urljoin(RSS_URL, src.strip())
            if absolute.startswith(("https://", "http://")) and absolute not in image_urls:
                image_urls.append(absolute)

    enclosure = item.find("enclosure")
    if enclosure is not None:
        src = enclosure.get("url")
        if src:
            absolute = urljoin(RSS_URL, src.strip())
            if absolute.startswith(("https://", "http://")) and absolute not in image_urls:
                image_urls.append(absolute)

    return caption, image_urls


def item_id(item: ET.Element) -> str:
    value = (item.findtext("guid") or item.findtext("link") or "").strip()
    return value


def item_timestamp(item: ET.Element) -> float:
    raw = item.findtext("pubDate") or ""
    try:
        dt = parsedate_to_datetime(raw)
        return dt.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _telegram_page_items() -> list[ET.Element]:
    """Read the public Telegram preview page directly, without an RSSHub service."""
    response = SESSION.get(TELEGRAM_PAGE_URL, timeout=(10, 20))
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    items: list[ET.Element] = []
    for wrap in soup.select(".tgme_widget_message_wrap"):
        message = wrap.select_one(".tgme_widget_message")
        if message is None:
            continue

        post_id = (message.get("data-post") or "").strip()
        if not post_id:
            continue

        caption_node = message.select_one(".tgme_widget_message_text")
        caption_html = str(caption_node) if caption_node else ""

        image_tags: list[str] = []
        for photo in message.select(".tgme_widget_message_photo_wrap"):
            style = photo.get("style") or ""
            match = re.search(r"""url\(['"]?(.*?)['"]?\)""", style)
            if match:
                image_tags.append(f'<img src="{match.group(1)}">')

        # Some Telegram page layouts expose the image as an ordinary img tag.
        for img in message.select(".tgme_widget_message_photo img"):
            src = img.get("src") or img.get("data-src")
            if src:
                image_tags.append(f'<img src="{src}">')

        description = caption_html + "".join(image_tags)
        item = ET.Element("item")
        ET.SubElement(item, "guid").text = post_id
        ET.SubElement(item, "link").text = "https://t.me/" + post_id
        ET.SubElement(item, "title").text = (
            caption_node.get_text(" ", strip=True) if caption_node else ""
        )
        ET.SubElement(item, "description").text = description

        time_node = message.select_one("time[datetime]")
        if time_node:
            ET.SubElement(item, "pubDate").text = time_node.get("datetime", "")
        items.append(item)

    if not items:
        raise BridgeError(
            "صفحه عمومی تلگرام باز شد، اما پستی پیدا نشد؛ ممکن است ساختار صفحه تغییر کرده باشد "
            "یا دسترسی به t.me محدود باشد."
        )
    return items


def fetch_feed() -> list[ET.Element]:
    """Try Telegram directly first, then use RSSHub mirrors as fallbacks."""
    errors: list[str] = []

    try:
        items = _telegram_page_items()
        print(f"دریافت مستقیم از تلگرام موفق بود: {len(items)} پست.")
        return items
    except (requests.RequestException, BridgeError) as exc:
        errors.append(f"تلگرام مستقیم: {exc}")

    for rss_url in RSS_URLS:
        try:
            response = SESSION.get(rss_url, timeout=(8, 15))
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = root.findall(".//item")
            if items:
                print(f"دریافت RSS از {rss_url} موفق بود.")
                return items
            errors.append(f"{rss_url}: فید خالی بود.")
        except (requests.RequestException, ET.ParseError) as exc:
            errors.append(f"{rss_url}: {exc}")

    raise BridgeError("هیچ منبعی برای دریافت پست‌ها در دسترس نیست. " + " | ".join(errors))


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {"initialized": False, "seen": []}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"initialized": bool(data.get("initialized")), "seen": list(data.get("seen") or [])}
    except (OSError, json.JSONDecodeError):
        pass
    return {"initialized": False, "seen": []}


def save_state(state: dict[str, Any]) -> None:
    temporary = STATE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(STATE_FILE)


def remember(state: dict[str, Any], identifier: str) -> None:
    seen = list(state.get("seen") or [])
    if identifier not in seen:
        seen.append(identifier)
    state["seen"] = seen[-5000:]
    save_state(state)


def process_item(token: str, item: ET.Element) -> str:
    caption, image_urls = item_caption_and_images(item)

    if not KEYWORD_RE.search(caption):
        return "رد شد: کپشن شامل girl یا boy یا set نبود."
    if not image_urls:
        return "رد شد: پست عکس نداشت."

    print(f"پست پذیرفته شد؛ تعداد عکس‌ها: {len(image_urls)}")
    downloaded = [download_image(url) for url in image_urls]

    # Send pairs as a single side-by-side image. A final odd image is sent alone.
    for index in range(0, len(downloaded), 2):
        if index + 1 < len(downloaded):
            payload = make_pair_jpeg(downloaded[index], downloaded[index + 1])
            name = f"pair_{index // 2 + 1}.jpg"
        else:
            payload = make_jpeg(downloaded[index])
            name = f"photo_{index + 1}.jpg"
        upload_and_send_image(token, payload, name)
        time.sleep(1)

    # The user requested the original caption once, as a separate text message
    # after all images have been sent.
    if caption.strip():
        rubika_call(token, "sendMessage", {"chat_id": RUBIKA_CHAT_ID, "text": caption.strip()})
    return "ارسال شد."


def main() -> int:
    print("پل عکس تلگرام به روبیکا")
    print("توکن فقط داخل همین پنجره وارد می‌شود؛ آن را برای کسی نفرستید.")
    token = getpass.getpass("توکن ربات روبیکا: ").strip()
    if not token:
        print("توکن خالی است.")
        return 2

    try:
        rubika_call(token, "getMe")
        print("اتصال به ربات روبیکا موفق بود.")
    except Exception as exc:
        print(f"اتصال روبیکا ناموفق بود: {exc}")
        return 2

    state = load_state()
    print(f"منبع اصلی: {TELEGRAM_PAGE_URL} (با RSSHub به‌عنوان جایگزین)")
    print("مقصد: کانال روبیکا با شناسهٔ تنظیم‌شده در برنامه")
    print("فیلتر: کپشن دارای یکی از کلمات girl / boy / set و حداقل یک عکس")
    print("شروع برنامه فقط پست‌های بعد از اولین اجرا را پردازش می‌کند.")

    while True:
        try:
            items = fetch_feed()
            if not items:
                print("هنوز پستی از RSS دریافت نشد؛ دوباره بررسی می‌کنم.")
                time.sleep(POLL_SECONDS)
                continue

            if not state.get("initialized"):
                baseline = [item_id(item) for item in items if item_id(item)]
                state["seen"] = baseline[-5000:]
                state["initialized"] = True
                save_state(state)
                print(f"آماده شد. {len(baseline)} پست فعلی قدیمی محسوب شدند و ارسال نمی‌شوند.")
            else:
                seen_set = set(state.get("seen") or [])
                new_items = [item for item in items if item_id(item) and item_id(item) not in seen_set]
                new_items.sort(key=item_timestamp)
                for item in new_items:
                    identifier = item_id(item)
                    try:
                        result = process_item(token, item)
                        print(result)
                        remember(state, identifier)
                    except Exception as exc:
                        print(f"این پست ارسال نشد و برای تلاش دوباره نگه داشته شد: {exc}")
                        # Stop here to preserve source order and retry this item next poll.
                        break

        except KeyboardInterrupt:
            print("\nبرنامه متوقف شد.")
            return 0
        except Exception as exc:
            print(f"خطای دریافت RSS: {exc}")

        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nبرنامه متوقف شد.")
        sys.exit(0)
