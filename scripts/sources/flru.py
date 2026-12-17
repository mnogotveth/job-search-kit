"""FL.ru: лента заказов рубрики /projects/category/programmirovanie/<подрубрика>/ (без логина)

RSS (/rss/...) и URL с ?query закрыты в robots.txt, поэтому читаем HTML ленты,
страницы /page-N/ (путь, не query). На странице до 30 карточек div[data-id=qa-lenta-N]:
ссылка /projects/<id>/<slug>.html, цена, тип («Заказ», «Вакансия», «Конкурс»),
время (относительное «41 минуту назад» или «4 декабря, 21:19», МСК), «N ответов».
Описание в ленте обрезано, полный текст на странице заказа (div#projectp<id>),
там же «Бюджет: ...» и «Опубликован 30.11.2026 в 13:33».
urls: общая лента рубрики, фильтруется regex include/exclude.
trusted_urls: узкие подрубрики (python, чат-боты, парсинг), только exclude.
Первая карточка ленты бывает закреплённой (старый заказ), она отсекается по дате.
"""


import datetime as dt
import html
import re
import time

from common import PAUSE, get, ld_blocks, site_url_ok, to_text  # noqa: F401

BASE = "https://www.fl.ru"
CAT = BASE + "/projects/category/programmirovanie/"
SITES = ("fl.ru",)
MSK = dt.timezone(dt.timedelta(hours=3))
MONTHS = {m: i for i, m in enumerate(
    "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(), 1)}
INCLUDE = (
    r"python|питон|пайтон|django|джанго|fastapi|flask|aiogram|telethon|pyrogram|"
    r"телеграм|telegram|тг[- ]?бот|\bбот|mini ?app|мини[- ]?ап|парс|scrap|скрап|selenium|"
    r"playwright|\bapi\b|\bапи\b|интеграц|автоматиз|скрипт|postgres|celery|docker|"
    r"backend|бэкенд|бекенд|webhook|вебхук|n8n"
)
EXCLUDE = (
    r"1с|1c\b|битрикс|bitrix|wordpress|вордпресс|tilda|тильд|opencart|joomla|unity|unreal|"
    r"android|андроид|\bios\b|flutter|swift|дизайн|верстк|figma|\bseo\b|\bсео\b|smm|курсов|"
    r"диплом|лаборатор|реферат|контрольн|отзыв|компас|php|laravel|javascript|react|vue|next\.js|node"
)
PY = re.compile(r"python|питон|пайтон|django|джанго|fastapi|aiogram", re.I)


def _when(raw, now=None):
    """'41 минуту назад' / '20 часов 40 минут назад' / '4 декабря, 21:19' / 'вчера, 12:00' -> datetime МСК"""
    now = now or dt.datetime.now(MSK)
    raw = re.sub(r"\s+", " ", html.unescape(raw or "")).strip().lower()
    if not raw:
        return None
    if "только что" in raw:
        return now
    if "назад" in raw:
        delta = dt.timedelta()
        for num, unit in re.findall(r"(\d+)\s*(сек|мин|час|дн|нед)", raw):
            n = int(num)
            delta += {"сек": dt.timedelta(seconds=n), "мин": dt.timedelta(minutes=n),
                      "час": dt.timedelta(hours=n), "дн": dt.timedelta(days=n),
                      "нед": dt.timedelta(weeks=n)}[unit]
        return now - delta
    m = re.search(r"(сегодня|вчера)\D*(\d{1,2}):(\d\d)", raw)
    if m:
        day = now.date() - dt.timedelta(days=1 if m.group(1) == "вчера" else 0)
        return dt.datetime(day.year, day.month, day.day, int(m.group(2)), int(m.group(3)), tzinfo=MSK)
    m = re.search(r"(\d{1,2}) ([а-я]+)(?: (\d{4}))?,? (\d{1,2}):(\d\d)", raw)
    if m and m.group(2) in MONTHS:
        year = int(m.group(3) or now.year)
        out = dt.datetime(year, MONTHS[m.group(2)], int(m.group(1)),
                          int(m.group(4)), int(m.group(5)), tzinfo=MSK)
        if not m.group(3) and out > now + dt.timedelta(days=1):
            out = out.replace(year=year - 1)
        return out
    return None


def _money(raw):
    txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).strip()
    txt = txt.replace("₽", " RUB").replace("₽", " RUB")
    txt = re.sub(r"(\d)\s+(?=\d)", r"\1", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt or "договор" in txt.lower():
        return "договорная"
    return txt


def _cards(page):
    for block in re.split(r'<div data-id="qa-lenta-\d+"', page)[1:]:
        link = re.search(r'href="(/projects/(\d+)/[^"]+\.html)"[^>]*>(.*?)</a>', block, re.S)
        if not link:
            continue
        price = re.search(r'b-post__price[^"]*">\s*<span[^>]*>(.*?)</span>\s*</div>', block, re.S)
        when = re.search(r'<span class="text-gray-opacity-4[^"]*">([^<]+)</span>', block)
        kind = re.search(r'b-post__bold[^>]*>([^<]+)<', block)
        resp = re.search(r'title="Количество ответов".*?</svg>\s*(\d+)', block, re.S)
        snippet = re.search(r'<div class="b-post__txt[^"]*">(.*?)</div>', block, re.S)
        yield {
            "id": link.group(2),
            "url": BASE + link.group(1),
            "title": to_text(link.group(3)),
            "salary": _money(price.group(1)) if price else "договорная",
            "when": when.group(1) if when else "",
            "kind": re.sub(r"\s+", " ", html.unescape(kind.group(1))).strip() if kind else "",
            "responses": int(resp.group(1)) if resp else 0,
            "snippet": to_text(snippet.group(1)) if snippet else "",
        }


def fetch_flru(cfg, log):
    days = cfg.get("days", 3)
    now = dt.datetime.now(MSK)
    since = now - dt.timedelta(days=days)
    inc = re.compile(cfg.get("include", INCLUDE), re.I)
    exc = re.compile(cfg.get("exclude", EXCLUDE), re.I)
    kinds = cfg.get("kinds", ["Заказ"])
    max_pages = cfg.get("max_pages", 3)
    targets = [(u, False) for u in cfg.get("urls", [CAT])] + \
              [(u, True) for u in cfg.get("trusted_urls", [])]
    # ссылки из config.json открываем только на fl.ru: секцию не направить на 127.0.0.1 или в локальную сеть
    for u, _ in [t for t in targets if not site_url_ok(t[0], SITES)]:
        log(f"flru: пропускаю {str(u)[:120]}: подходят только ссылки https://www.fl.ru/...")
    targets = [t for t in targets if site_url_ok(t[0], SITES)]
    items = {}
    for base_url, trusted in targets:
        base_url = base_url.rstrip("/") + "/"
        for page_no in range(1, max_pages + 1):
            url = base_url if page_no == 1 else f"{base_url}page-{page_no}/"
            try:
                page = get(url)
            except Exception as exc_:
                log(f"flru: ошибка {url}: {exc_}")
                break
            cards = list(_cards(page))
            fresh = kept = 0
            for c in cards:
                posted = _when(c["when"], now)
                if not posted or posted < since:
                    continue
                fresh += 1
                if kinds and not any(c["kind"].startswith(k) for k in kinds):
                    continue
                if c["id"] in items or (exc.search(c["title"]) and not PY.search(c["title"])):
                    continue
                if not trusted and not inc.search(c["title"] + "\n" + c["snippet"]):
                    continue
                items[c["id"]] = {
                    "source": "flru",
                    "id": c["id"],
                    "title": c["title"],
                    "company": "",
                    "salary": c["salary"],
                    "city": "",
                    "published": posted.isoformat(timespec="minutes"),
                    "url": c["url"],
                    "formats": "фриланс-заказ",
                    "responses": c["responses"],
                }
                kept += 1
            log(f"flru: {url} карточек {len(cards)}, свежих {fresh}, взято {kept}")
            time.sleep(PAUSE)
            # дальше листать, только если вся страница свежая (первая карточка может быть закреплённой)
            if not cards or fresh < len(cards) - 1:
                break
    return list(items.values())


def detail_flru(item):
    page = get(item["url"])
    body = re.search(r'<div id="projectp\d+"[^>]*>(.*?)</div>', page, re.S)
    budget = re.search(r"Бюджет:\s*(?:<[^>]+>\s*)*([^<]+(?:<span[^>]*>.*?</span>)?)", page, re.S)
    if budget:
        item["salary"] = _money(budget.group(1))
    pub = re.search(r"Опубликован\s*(\d\d)\.(\d\d)\.(\d{4})\s*в\s*(\d\d):(\d\d)", page)
    if pub:
        d, m, y, hh, mm = map(int, pub.groups())
        item["published"] = dt.datetime(y, m, d, hh, mm, tzinfo=MSK).isoformat(timespec="minutes")
    term = re.search(r"Срок[^:<]{0,30}:\s*(?:<[^>]+>\s*)*([^<]{1,60})", page)
    if term:
        item["deadline"] = re.sub(r"\s+", " ", html.unescape(term.group(1))).strip()
    resp = re.search(r'title="Количество ответов".*?</svg>\s*(\d+)', page, re.S)
    if resp:
        item["responses"] = int(resp.group(1))
    return to_text(body.group(1)) if body else ""
