"""Telegram: публичная веб-лента t.me/s/<канал>, ~20 постов на страницу. pages (до 10) листает назад через ?before=,
пока посты свежее days и на странице есть хоть один ещё не виденный"""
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
    pages = max(1, min(int(cfg.get("pages", 1)), 10))
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    seen = cfg.get("_seen") or {}
    items = []
    for channel in cfg.get("channels", []):
        if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
            log(f"telegram: странное имя канала, пропускаю: {str(channel)[:40]!r}")
            continue
        found = []
        before = None
        for _ in range(pages):
            url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
            try:
                page = get(url)
            except Exception as exc:
                log(f"telegram {channel}: ошибка {exc}")
                break
            all_posts = parse_posts(page, channel)
            found += [p for p in all_posts if dt.datetime.fromisoformat(p["published"]) >= since]
            time.sleep(PAUSE)
            ids = [int(p["id"]) for p in all_posts if p["id"].isdigit()]
            # листаем дальше, только если вся страница свежая и есть куда
            if not ids or min(ids) <= 1:
                break
            if any(dt.datetime.fromisoformat(p["published"]) < since for p in all_posts):
                break
            # вся страница уже виденная: дальше то, что забрал прошлый прогон
            if all(f"tg-{channel}:{p['id']}" in seen for p in all_posts):
                break
            before = min(ids)
        seen_ids = set()
        found = [p for p in found if not (p["id"] in seen_ids or seen_ids.add(p["id"]))]
        items += found
        log(f"telegram {channel}: {len(found)} постов за {days} дн.")
    return items
