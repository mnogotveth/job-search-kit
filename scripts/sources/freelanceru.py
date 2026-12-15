"""Freelance.ru: лента заданий /task (без логина)

Фильтры GET-формы: c[]=<категория> (4 = «Веб-разработка и IT», 724 = «ИИ и Нейросети»),
q=<поиск>, a=1 (доступные всем) и v=1 (премиум). ?page= закрыта в robots.txt, поэтому
берём только первую страницу (25 заданий, для IT это ~5 дней) и добираем поиском q=.
Карточка article.task-card: /task/view/<id>, title, обрезанное описание, дата в title="дд.мм.гггг чч:мм"
(МСК), число ответов (fa-comments), «Гонорар», «Срок: N дней», метка «Только для Премиум».
Большинство IT-заданий «Только для Премиум»: отвечать можно только с платным аккаунтом,
но текст читается и без него. Детали: /task/view/<id>, та же карточка с полным текстом.
queries: список параметров; у каждого можно задать "filter": false, тогда без regex include.
"""


import datetime as dt
import html
import re
import time
import urllib.parse

from common import PAUSE, get, ld_blocks, to_text  # noqa: F401

BASE = "https://freelance.ru"
MSK = dt.timezone(dt.timedelta(hours=3))
INCLUDE = (
    r"python|питон|пайтон|django|джанго|fastapi|flask|aiogram|telethon|pyrogram|"
    r"телеграм|telegram|тг[- ]?бот|\bбот|mini ?app|мини[- ]?ап|парс|scrap|скрап|selenium|"
    r"playwright|\bapi\b|\bапи\b|интеграц|автоматиз|скрипт|postgres|celery|docker|"
    r"backend|бэкенд|бекенд|webhook|вебхук|n8n"
)
EXCLUDE = (
    r"1с|1c\b|битрикс|bitrix|wordpress|вордпресс|tilda|тильд|opencart|joomla|unity|unreal|godot|"
    r"android|андроид|\bios\b|flutter|swift|дизайн|верстк|figma|\bseo\b|\bсео\b|smm|курсов|"
    r"диплом|лаборатор|реферат|контрольн|отзыв|модератор|php|laravel|javascript|react|vue|"
    r"next\.js|node|steam|видео|монтаж"
)
PY = re.compile(r"python|питон|пайтон|django|джанго|fastapi|aiogram", re.I)


def _clean(raw):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).strip()


def _card(art):
    link = re.search(r'href="/task/view/(\d+)"\s+title="([^"]*)"', art)
    if not link:
        return None
    when = re.search(r'task-card__foot-item" title="(\d\d)\.(\d\d)\.(\d{4}) (\d\d):(\d\d)"', art)
    published = ""
    if when:
        d, m, y, hh, mm = map(int, when.groups())
        published = dt.datetime(y, m, d, hh, mm, tzinfo=MSK).isoformat(timespec="minutes")
    desc = re.search(r'<p class="task-card__desc">(.*?)</p>', art, re.S)
    budget = re.search(r'task-card__budget">(.*?)</div>', art, re.S)
    salary = _clean(budget.group(1)).replace("₽", "RUB") if budget else ""
    salary = re.sub(r"(\d)\s+(?=\d)", r"\1", salary)
    if not salary or "индивидуально" in salary or "договор" in salary:
        salary = "договорная"
    term = re.search(r"Срок:\s*([^<]+)", art)
    resp = re.search(r'fa-comments"[^>]*></i>\s*<strong>(\d+)', art)
    chips = [_clean(c) for c in re.findall(r'class="task-chip[^"]*">([^<]+)<', art)]
    exp = re.search(r"Опыт:\s*<strong>([^<]+)", art)
    out = {
        "id": link.group(1),
        "title": html.unescape(link.group(2)).strip(),
        "salary": salary,
        "published": published,
        "url": f"{BASE}/task/view/{link.group(1)}",
        "responses": int(resp.group(1)) if resp else 0,
        "premium": "task-card--premium" in art[:200] or "Только для Премиум" in art,
        "skills": ", ".join(c for c in chips if c and not c.startswith("+")),
        "text": to_text(desc.group(1)) if desc else "",
    }
    if term:
        out["deadline"] = _clean(term.group(1))
    if exp:
        out["experience"] = _clean(exp.group(1))
    return out


def _articles(page):
    return re.findall(r'(<article class="task-card[^"]*"[^>]*>.*?</article>)', page, re.S)


def fetch_freelanceru(cfg, log):
    days = cfg.get("days", 3)
    since = (dt.datetime.now(MSK) - dt.timedelta(days=days)).isoformat(timespec="minutes")
    inc = re.compile(cfg.get("include", INCLUDE), re.I)
    exc = re.compile(cfg.get("exclude", EXCLUDE), re.I)
    skip_premium = cfg.get("skip_premium", False)
    items = {}
    for params in cfg.get("queries") or [{"c[]": "4"}]:
        params = dict(params)
        use_filter = params.pop("filter", True)
        query = {"a": "1", "v": "1", **params}
        url = f"{BASE}/task?" + urllib.parse.urlencode(query, doseq=True)
        try:
            page = get(url)
        except Exception as exc_:
            log(f"freelanceru: ошибка {url}: {exc_}")
            continue
        cards = [c for c in map(_card, _articles(page)) if c]
        kept = 0
        for c in cards:
            if c["id"] in items or not c["published"] or c["published"] < since:
                continue
            if skip_premium and c["premium"]:
                continue
            if exc.search(c["title"]) and not PY.search(c["title"]):
                continue
            if use_filter and not inc.search(f'{c["title"]}\n{c["text"]}\n{c["skills"]}'):
                continue
            # описание в ленте обрезано («...»), полный текст даёт detail
            c.pop("text")
            items[c["id"]] = {
                "source": "freelanceru",
                "company": "",
                "city": "",
                "formats": "фриланс-заказ",
                **c,
            }
            kept += 1
        log(f"freelanceru: {params} карточек {len(cards)}, взято {kept}")
        time.sleep(PAUSE)
    return list(items.values())


def _detail_public(item, page):
    """Задание «Видно всем»: своя вёрстка, h1 + текст до div.tv-hero__meta, плитки tv-meta-item"""
    body = re.search(r"</h1>(.*?)<div class=\"tv-hero__meta\">", page, re.S)
    budget = re.search(r'tv-meta-item__val--budget">(.*?)</div>', page, re.S)
    if budget:
        sal = re.sub(r"(\d)\s+(?=\d)", r"\1", _clean(budget.group(1)).replace("₽", "RUB"))
        item["salary"] = "договорная" if ("индивидуально" in sal or not sal) else sal
    for lbl, key in (("Срок", "deadline"), ("Опыт", "experience")):
        m = re.search(rf'tv-meta-item__lbl">{lbl}</div>\s*<div class="tv-meta-item__val">(.*?)</div>', page, re.S)
        if m:
            item[key] = _clean(m.group(1))
    who = re.search(r'class="cust__name">([^<]+)<', page)
    if who:
        item["company"] = _clean(who.group(1))
    item["premium"] = False
    return to_text(body.group(1)) if body else ""


def detail_freelanceru(item):
    page = get(item["url"])
    arts = _articles(page)
    card = _card(arts[0]) if arts else None
    if not card:
        return _detail_public(item, page)
    for key in ("salary", "published", "responses", "deadline", "experience", "skills"):
        if card.get(key):
            item[key] = card[key]
    item["premium"] = card["premium"]
    return card["text"]
