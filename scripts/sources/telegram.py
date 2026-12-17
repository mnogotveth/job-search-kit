"""Telegram: публичная веб-лента t.me/s/<канал>, последние ~20 постов"""
import datetime as dt
import re
import time

from common import PAUSE, get, to_text

CHANNEL_RE = re.compile(r"[A-Za-z0-9_]{4,32}")


def parse_posts(page, channel, since=None):
    """Посты канала со страницы t.me/s/<канал>: только свежее since (datetime с часовым поясом)"""
    items = []
    for chunk in (page or "").split('data-post="')[1:]:
        post = chunk.split('"', 1)[0]
        body = re.search(
            r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', chunk, re.S
        )
        when = re.search(r'<time datetime="([^"]+)"', chunk)
        if not body or not when:
            continue
        try:
            posted = dt.datetime.fromisoformat(when.group(1))
        except ValueError:
            continue
        if since is not None and posted < since:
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
    return items


def channel_found(page):
    """Есть ли на странице лента канала: у несуществующего или закрытого канала её нет"""
    return "tgme_channel_info" in (page or "") or 'data-post="' in (page or "")


def fetch_telegram(cfg, log):
    days = cfg.get("days", 3)
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    items = []
    for channel in cfg.get("channels", []):
        if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
            log(f"telegram: странное имя канала, пропускаю: {str(channel)[:40]!r}")
            continue
        try:
            page = get(f"https://t.me/s/{channel}")
        except Exception as exc:
            log(f"telegram {channel}: ошибка {exc}")
            continue
        found = parse_posts(page, channel, since)
        items += found
        log(f"telegram {channel}: {len(found)} постов за {days} дн.")
        time.sleep(PAUSE)
    return items
