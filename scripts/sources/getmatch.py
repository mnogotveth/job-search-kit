"""getmatch.ru: открытый JSON API /api/offers (без логина)

Список: /api/offers?sp=python&limit=100&offset=0, сортировка примерно по дате,
но сверху бывают закреплённые старые офферы. Фильтр sp работает только по
слагу специальности (python, go, java...), текстовый поиск API игнорирует.
Детали: /api/offers/<id>, там полный description (HTML), грейд, стек, опыт.
"""
import datetime as dt
import json
import time
import urllib.parse

from common import PAUSE, get, to_text


BASE = "https://getmatch.ru"
FORMATS = {
    "remote": "удалёнка",
    "hybrid": "гибрид",
    "office": "офис",
    "relocation_company": "релокация",
}


def gm_money(o):
    if o.get("salary_hidden") or not (o.get("salary_display_from") or o.get("salary_display_to")):
        return "не указана"
    lo, hi = o.get("salary_display_from"), o.get("salary_display_to")
    parts = []
    if lo:
        parts.append(f"от {lo}")
    if hi:
        parts.append(f"до {hi}")
    tax = {"net": " на руки", "gross": " до вычета"}.get(o.get("salary_taxes"), "")
    return " ".join(parts) + f" {o.get('salary_currency') or ''}{tax}".rstrip()


def gm_where(o):
    locs = o.get("location_items") or []
    cities = ", ".join(dict.fromkeys(loc.get("label", "") for loc in locs if loc.get("label")))
    formats = ", ".join(dict.fromkeys(FORMATS.get(loc.get("format"), loc.get("format", "")) for loc in locs))
    return cities, formats


def abroad_onsite(o):
    """Все локации вне России и не удалёнка: офис на Кипре, в Омане и т.п."""
    reqs = o.get("location_requirements") or []
    if not reqs:
        return False
    for r in reqs:
        if r.get("format") == "remote" or "russia" in (r.get("ancestors") or []):
            return False
    return True


def fetch_getmatch(cfg, log):
    days = cfg.get("days", 14)
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    limit = int(cfg.get("limit", 100))
    items = {}
    for params in cfg.get("queries", [{"sp": "python"}]):
        offset, total = 0, None
        while total is None or offset < total:
            q = {**params, "limit": limit, "offset": offset}
            url = f"{BASE}/api/offers?" + urllib.parse.urlencode(q)
            try:
                data = json.loads(get(url))
            except Exception as exc:
                log(f"getmatch: ошибка {url}: {exc}")
                break
            total = min((data.get("meta") or {}).get("total", 0), limit * cfg.get("max_pages", 3))
            offers = data.get("offers") or []
            for o in offers:
                published = o.get("published_at") or ""
                if published[:10] < since or not o.get("is_active", True):
                    continue
                if cfg.get("skip_abroad_onsite", True) and abroad_onsite(o):
                    continue
                cities, formats = gm_where(o)
                oid = str(o.get("id"))
                items[oid] = {
                    "source": "getmatch",
                    "id": oid,
                    "title": o.get("position", ""),
                    "company": (o.get("company") or {}).get("name", "").strip(),
                    "salary": gm_money(o),
                    "city": cities,
                    "published": published,
                    "url": BASE + (o.get("url") or f"/vacancies/{oid}"),
                    "formats": formats,
                    "letter_required": bool(o.get("cover_letter_required")),
                    "text": to_text(o.get("offer_description") or ""),
                }
            offset += limit
            time.sleep(PAUSE)
            if not offers:
                break
        log(f"getmatch: {len(items)} свежих за {days} дн. по {params}")
    return list(items.values())


def detail_getmatch(item):
    o = json.loads(get(f"{BASE}/api/offers/{item['id']}"))
    item["salary"] = gm_money(o)
    item["company"] = (o.get("company") or {}).get("name", item.get("company", "")).strip()
    cities, formats = gm_where(o)
    item["city"], item["formats"] = cities or item.get("city", ""), formats or item.get("formats", "")
    seniority = ", ".join(o.get("seniorities") or []) or o.get("seniority") or ""
    years = o.get("required_years_of_experience")
    item["experience"] = ", ".join(x for x in [seniority, f"от {years} лет" if years else ""] if x)
    item["skills"] = ", ".join(s.get("name", "") for s in o.get("skills_objects") or [])
    eng = (o.get("english_level") or {}).get("name")
    parts = [
        to_text(o.get("offer_description") or ""),
        to_text(o.get("description") or o.get("description_html") or ""),
        to_text(o.get("stack_description") or ""),
    ]
    if eng:
        parts.append(f"Английский: {eng}")
    return "\n\n".join(p for p in parts if p)
