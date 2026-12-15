"""Kwork, биржа проектов: kwork.ru/projects?c=<рубрика> (без логина)

Весь список лежит JSON в window.stateData -> wantsListData.pagination.data,
там же полный текст заказа (description), бюджет (priceLimit, допустимый
possiblePriceLimit), число предложений (kwork_count), даты create/active/expire (МСК).
На странице 12 заказов. Пагинация ?page= закрыта в robots.txt, поэтому
рубрику с большим числом заказов режем фильтром бюджета prices-filters[]=0..4
(<1k, 1-3k, 3-10k, 10-30k, 30k+, можно списком). Если total > показанных, пишем в лог.
Kwork (Qrator) после ~20 запросов за несколько минут отдаёт 403 / 302 на /not_access.php: держим паузу cfg["pause"] (4 с) и 4-6 запросов
за прогон, на первом 403 останавливаемся.
Рубрики «Разработка и IT» (c=11): 41 скрипты/боты/mini apps, 37 создание сайта,
38 доработка сайта, 80 десктоп, 255 сервера, 81 юзабилити/тесты.
published = date_active (заказ поднят в ленту), created = date_create.
Заказы, созданные раньше max_created_days (30), отбрасываем: это вечные переподнятые.
Детали: /projects/<id>/view, тот же stateData -> wantData.
"""


import datetime as dt
import html
import json
import re
import time
import urllib.parse

from common import PAUSE, get, ld_blocks, to_text  # noqa: F401

BASE = "https://kwork.ru"
MSK = dt.timezone(dt.timedelta(hours=3))
INCLUDE = (
    r"python|питон|пайтон|django|джанго|fastapi|flask|aiogram|telethon|pyrogram|"
    r"телеграм|telegram|тг[- ]?бот|\bбот|mini ?app|мини[- ]?ап|парс|scrap|скрап|selenium|"
    r"playwright|\bapi\b|\bапи\b|интеграц|автоматиз|скрипт|postgres|celery|docker|"
    r"backend|бэкенд|бекенд|webhook|вебхук|n8n"
)
EXCLUDE = (
    r"1с|1c\b|битрикс|bitrix|wordpress|вордпресс|tilda|тильд|opencart|joomla|unity|unreal|"
    r"android|\bios\b|flutter|swift|дизайн|верстк|figma|\bseo\b|\bсео\b|smm|курсов|диплом|"
    r"лаборатор|реферат|контрольн|отзыв|php|laravel|javascript|react|vue|next\.js|node"
)
PY = re.compile(r"python|питон|пайтон|django|джанго|fastapi|aiogram", re.I)


def _state(page):
    key = "window.stateData="
    i = page.find(key)
    if i < 0:
        return {}
    data, _ = json.JSONDecoder().raw_decode(page, i + len(key))
    return data


def _msk(stamp):
    """'2026-12-05 22:46:53' (МСК) -> datetime"""
    try:
        return dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK)
    except (TypeError, ValueError):
        return None


def _budget(want):
    def num(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0

    price, top = num(want.get("priceLimit")), num(want.get("possiblePriceLimit"))
    if not price:
        return "договорная"
    out = f"до {price} RUB"
    if top > price:
        out += f" (допустимо до {top})"
    return out


def _fill(item, want):
    created = _msk(want.get("date_create"))
    active = _msk(want.get("date_active")) or created
    item.update({
        "title": html.unescape(want.get("name", "")).strip(),
        "company": (want.get("user") or {}).get("username", ""),
        "salary": _budget(want),
        "published": active.isoformat() if active else "",  # поднят в ленту
        "created": created.isoformat() if created else "",
        "responses": int(want.get("kwork_count") or 0),
        "text": to_text((want.get("description") or "").replace("\n", "<br>")),
    })
    expire = _msk(want.get("date_expire"))
    if expire:
        item["expires"] = expire.isoformat()  # до когда принимают предложения
    return item


def fetch_kwork(cfg, log):
    days = cfg.get("days", 3)
    since = dt.datetime.now(MSK) - dt.timedelta(days=days)
    # заказчики годами переподнимают одни и те же копеечные заказы, старше max_created_days не берём
    born_after = dt.datetime.now(MSK) - dt.timedelta(days=cfg.get("max_created_days", 30))
    inc = re.compile(cfg.get("include", INCLUDE), re.I)
    exc = re.compile(cfg.get("exclude", EXCLUDE), re.I)
    pause = max(PAUSE, cfg.get("pause", 4))
    trusted = {str(c) for c in cfg.get("trusted_categories", ["41"])}
    items = {}
    queries = cfg.get("queries") or [{"c": "41"}]
    for params in queries:
        url = f"{BASE}/projects?" + urllib.parse.urlencode(params, doseq=True)
        try:
            state = _state(get(url))
        except Exception as exc_:
            log(f"kwork: ошибка {url}: {exc_}")
            if "403" in str(exc_):
                log("kwork: 403, сайт режет частые запросы, остаток пропускаю")
                break
            time.sleep(pause)
            continue
        pag = (state.get("wantsListData") or {}).get("pagination") or {}
        wants = pag.get("data") or []
        total = pag.get("total") or len(wants)
        if total > len(wants):
            log(f"kwork: {params} показано {len(wants)} из {total}, сузьте фильтром prices-filters[]")
        kept = 0
        for w in wants:
            wid = str(w.get("id") or "")
            if not wid or wid in items or w.get("status") != "active":
                continue
            stamps = [s for s in (_msk(w.get("date_create")), _msk(w.get("date_active"))) if s]
            if not stamps or max(stamps) < since or min(stamps) < born_after:
                continue
            title = html.unescape(w.get("name", ""))
            blob = title + "\n" + html.unescape(w.get("description") or "")
            if (exc.search(title) and not PY.search(title)):
                continue
            if str(w.get("category_id")) not in trusted and not inc.search(blob):
                continue
            items[wid] = _fill({
                "source": "kwork",
                "id": wid,
                "city": "",
                "url": f"{BASE}/projects/{wid}/view",
                "formats": "фриланс-заказ",
            }, w)
            kept += 1
        log(f"kwork: {params} в выдаче {len(wants)}/{total}, взято {kept}")
        time.sleep(pause)
    return list(items.values())


def detail_kwork(item):
    """Полный текст уже есть в выдаче; сеть трогаем, только если его нет (Qrator банит за частые запросы)"""
    if item.get("text"):
        return item["text"]
    state = _state(get(item["url"]))
    want = state.get("wantData") or {}
    if not want:
        return item.get("text", "")
    _fill(item, want)
    return item["text"]
