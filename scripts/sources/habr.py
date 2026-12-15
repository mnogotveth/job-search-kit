"""Хабр Карьера: JSON /api/frontend/vacancies (тот же, что дёргает их фронт, без логина)

Параметры как в URL сайта: q, skills[]=446 (Python), s[]=2 (бэкенд), remote=true,
locations[]=c_<код города>, sort=date, type=all, page=N. 25 вакансий на страницу.
Детали: страница /vacancies/<id>, JSON в <script data-ssr-state> (+ JobPosting в ld+json).
"""
import datetime as dt
import json
import re
import time
import urllib.parse

from common import PAUSE, get, ld_blocks, to_text

BASE = "https://career.habr.com"


def ssr_state(page):
    m = re.search(r'<script type="application/json" data-ssr-state="true">(.*?)</script>', page, re.S)
    return json.loads(m.group(1)) if m else {}


def habr_money(sal):
    return (sal or {}).get("formatted") or "не указана"


def habr_city(v):
    locs = [loc.get("title", "") for loc in v.get("locations") or [] if loc.get("title")]
    return ", ".join(locs)


def fetch_habr(cfg, log):
    days = cfg.get("days", 14)
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    items = {}
    for params in cfg.get("queries", []):
        params = {"sort": "date", "type": "all", **params}
        for page_no in range(1, cfg.get("max_pages", 2) + 1):
            url = f"{BASE}/api/frontend/vacancies?" + urllib.parse.urlencode({**params, "page": page_no})
            try:
                data = json.loads(get(url))
            except Exception as exc:
                log(f"habr: ошибка {url}: {exc}")
                break
            found = data.get("list") or []
            stale = False
            for v in found:
                published = (v.get("publishedDate") or {}).get("date", "")
                if published[:10] < since:
                    stale = True
                    continue
                vid = str(v.get("id"))
                sal = v.get("salary") or {}
                items[vid] = {
                    "source": "habr",
                    "id": vid,
                    "title": v.get("title", "").strip(),
                    "company": (v.get("company") or {}).get("title", ""),
                    "salary": habr_money(sal),
                    "city": habr_city(v),
                    "published": published,
                    "url": BASE + (v.get("href") or f"/vacancies/{vid}"),
                    "formats": "можно удалённо" if v.get("remoteWork") else "",
                    "experience": v.get("qualification") or "",
                    "skills": ", ".join(s.get("title", "") for s in v.get("skills") or []),
                }
            time.sleep(PAUSE)
            meta = data.get("meta") or {}
            if stale or page_no >= meta.get("totalPages", 1):
                break
        log(f"habr: {len(items)} всего после {params}")
    return list(items.values())


def detail_habr(item):
    page = get(item["url"])
    v = ssr_state(page).get("vacancy") or {}
    text = to_text(v.get("description", ""))
    if v:
        item["salary"] = habr_money(v.get("salary"))
        item["company"] = (v.get("company") or {}).get("title", item.get("company", ""))
        item["city"] = v.get("humanCityNames") or item.get("city", "")
        item["experience"] = v.get("qualification") or item.get("experience", "")
        item["skills"] = ", ".join(s.get("title", "") for s in v.get("skills") or []) or item.get("skills", "")
        fmt = ["можно удалённо" if v.get("remoteWork") else "офис", v.get("employmentType") or ""]
        item["formats"] = ", ".join(x for x in fmt if x)
        if (v.get("predictedSalary") or {}).get("formatted") and item["salary"] == "не указана":
            item["salary"] = f"не указана (оценка Хабра: {v['predictedSalary']['formatted']})"
        if v.get("externalLink"):
            text += f"\n\nОтклик на сайте компании: {v['externalLink']}"
    if not text:
        for block in ld_blocks(page):
            if block.get("@type") == "JobPosting":
                item["published"] = item.get("published") or block.get("datePosted", "")
                text = to_text(block.get("description", ""))
                break
    return text
