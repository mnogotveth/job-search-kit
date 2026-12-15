"""Telegram: публичная веб-лента t.me/s/<канал>, последние ~20 постов"""
import datetime as dt
import re
import time

from common import PAUSE, get, to_text


def fetch_telegram(cfg, log):
    days = cfg.get("days", 3)
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    items = []
    for channel in cfg.get("channels", []):
        try:
            page = get(f"https://t.me/s/{channel}")
        except Exception as exc:
            log(f"telegram {channel}: ошибка {exc}")
            continue
        chunks = page.split('data-post="')[1:]
        count = 0
        for chunk in chunks:
            post = chunk.split('"', 1)[0]
            body = re.search(
                r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', chunk, re.S
            )
            when = re.search(r'<time datetime="([^"]+)"', chunk)
            if not body or not when:
                continue
            posted = dt.datetime.fromisoformat(when.group(1))
            if posted < since:
                continue
            text = to_text(body.group(1))
            first = next((ln for ln in text.splitlines() if ln.strip()), "")
            items.append(
                {
                    "source": f"tg-{channel}",
                    "id": post.split("/")[-1],
                    "title": first[:120],
                    "company": "",
                    "salary": "см. текст",
                    "city": "",
                    "published": when.group(1),
                    "url": f"https://t.me/{post}",
                    "text": text,
                }
            )
            count += 1
        log(f"telegram {channel}: {count} постов за {days} дн.")
        time.sleep(PAUSE)
    return items
