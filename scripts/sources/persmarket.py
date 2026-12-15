"""pers.market: публичный JSON API /api/v1/vacancies (без авторизации, robots.txt не закрывает)

Сортировка по дате работает с фильтром tag=..., а с search=... выдача идёт по релевантности.
В списке уже есть полный текст (description, HTML) и дата publishedAt.
Детали: JobPosting в ld+json на /vacancies/<slug>.
"""
import json
import re
import time
import urllib.parse

from common import get, to_text, ld_blocks, PAUSE

BASE = "https://pers.market"
CURRENCY = {1: "RUB", 2: "USD", 3: "EUR", 4: "BYN", 5: "KZT", 6: "INR", 7: "UZS",
            8: "AED", 9: "AMD", 10: "AZN", 11: "TRY", 12: "CNY", 13: "KGS"}
FORMAT_RU = {"remote": "удалённо", "hybrid": "гибрид", "onsite": "офис"}


def _salary(lo, hi, cur_id):
    parts = ([f"от {lo}"] if lo else []) + ([f"до {hi}"] if hi else [])
    if not parts:
        return "не указана"
    return " ".join(parts) + f" {CURRENCY.get(cur_id, '')}".rstrip()


def fetch_persmarket(cfg, log):
    items = {}
    pages = int(cfg.get("pages", 1))
    for params in cfg.get("queries", []):
        for page in range(1, pages + 1):
            query = {"page": page, "itemsPerPage": cfg.get("per_page", 50),
                     "sort": "date", "order": "desc", **params}
            url = f"{BASE}/api/v1/vacancies?" + urllib.parse.urlencode(query)
            try:
                data = json.loads(get(url))
            except Exception as exc:
                log(f"persmarket: ошибка {url}: {exc}")
                break
            found = data.get("items") or []
            for v in found:
                slug = v.get("slug", "")
                if not slug:
                    continue
                vid = slug.rsplit("-", 1)[-1]
                city = ", ".join(v.get("cityNames") or [])
                country = v.get("countryName") or ""
                tags = [t.get("name", "") for t in v.get("tags") or []]
                items[vid] = {
                    "source": "persmarket",
                    "id": vid,
                    "title": v.get("name", ""),
                    "company": v.get("companyName") or "",
                    "salary": _salary(v.get("salaryMin"), v.get("salaryMax"), v.get("currencyId")),
                    "city": ", ".join(x for x in (country, city) if x),
                    "published": (v.get("publishedAt") or "")[:10],
                    "url": f"{BASE}/vacancies/{slug}",
                    "formats": ", ".join(FORMAT_RU.get(f, f) for f in v.get("formats") or []),
                    "skills": ", ".join(tags),
                    "text": to_text(v.get("description") or ""),
                }
            log(f"persmarket: {len(found)} в выдаче {params} стр. {page} (всего {data.get('total')})")
            time.sleep(PAUSE)
            if len(found) < query["itemsPerPage"]:
                break
    return list(items.values())


def detail_persmarket(item):
    for block in ld_blocks(get(item["url"])):
        if not isinstance(block, dict) or block.get("@type") != "JobPosting":
            continue
        org = block.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            item["company"] = org["name"]
        if block.get("datePosted"):
            item["published"] = block["datePosted"][:10]
        if block.get("jobLocationType") == "TELECOMMUTE" and not item.get("formats"):
            item["formats"] = "удалённо"
        sal = block.get("baseSalary")
        if isinstance(sal, dict):
            val = sal.get("value") or {}
            lo, hi = val.get("minValue"), val.get("maxValue")
            parts = ([f"от {lo}"] if lo else []) + ([f"до {hi}"] if hi else [])
            if parts:
                item["salary"] = " ".join(parts) + f" {sal.get('currency', '')}".rstrip()
        exp = re.search(r"Опыт работы:\s*([^<\n]+)", block.get("description", ""))
        if exp:
            item["experience"] = exp.group(1).strip()
        return to_text(block.get("description", ""))
    return item.get("text", "")
