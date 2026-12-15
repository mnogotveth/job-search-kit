"""unjobs.ru: срезы каталога /vakansii/<slug> (статический HTML, сначала свежие)

Список: страницы /vakansii/<slug>, /vakansii/<slug>/2 ... (по 30 вакансий),
даты из RSS /vakansii/<slug>/feed.xml. Детали: JobPosting в ld+json на /vacancy/<id>.
/api/ закрыт в robots.txt, поэтому его не трогаем.
"""
import email.utils
import html
import re
import time

from common import get, to_text, ld_blocks, PAUSE

BASE = "https://unjobs.ru"
GRADES = {"Стажёр", "Джуниор", "Мидл", "Сеньор", "Лид"}
FORMATS = {"удалённо", "гибрид", "офис", "remote"}

CARD = re.compile(
    r'<li><a href="/vacancy/([^"]+)">(.*?)</a>(.*?)<span class="co-list__meta">(.*?)</span></li>',
    re.S,
)


def _rss_dates(slug):
    try:
        xml = get(f"{BASE}/vakansii/{slug}/feed.xml")
    except Exception:
        return {}
    out = {}
    for item in re.findall(r"<item>(.*?)</item>", xml, re.S):
        guid = re.search(r"<guid>[^<]*/vacancy/([^<?]+)</guid>", item)
        pub = re.search(r"<pubDate>([^<]+)</pubDate>", item)
        if guid and pub:
            try:
                out[guid.group(1)] = email.utils.parsedate_to_datetime(pub.group(1)).date().isoformat()
            except (TypeError, ValueError):
                pass
    return out


def _parse_meta(meta):
    parts = [html.unescape(p).strip() for p in meta.split(" · ")]
    res = {"company": parts[0] if parts else "", "grade": "", "salary": "", "format": "", "city": ""}
    rest = []
    for i, p in enumerate(parts[1:], 1):
        if p in GRADES:
            res["grade"] = p
        elif p.lower() in FORMATS and i == len(parts) - 1:
            res["format"] = p
        elif "₽" in p or "$" in p or "€" in p or "договор" in p or "тысяч" in p:
            res["salary"] = p
        else:
            rest.append(p)
    res["city"] = ", ".join(r for r in rest if r not in ("из",))
    return res


def fetch_unjobs(cfg, log):
    items = {}
    pages = int(cfg.get("pages", 1))
    for slug in cfg.get("slices", []):
        dates = _rss_dates(slug)
        time.sleep(PAUSE)
        for page in range(1, pages + 1):
            url = f"{BASE}/vakansii/{slug}" + (f"/{page}" if page > 1 else "")
            try:
                body = get(url)
            except Exception as exc:
                log(f"unjobs: ошибка {url}: {exc}")
                break
            found = CARD.findall(body)
            for vid, title, badges, meta in found:
                m = _parse_meta(meta)
                items.setdefault(vid, {
                    "source": "unjobs",
                    "id": vid,
                    "title": html.unescape(title).strip(),
                    "company": m["company"],
                    "salary": m["salary"] if m["salary"] and "договор" not in m["salary"] else "не указана",
                    "city": m["city"],
                    "published": dates.get(vid, ""),
                    "url": f"{BASE}/vacancy/{vid}",
                    "experience": m["grade"],
                    "formats": m["format"],
                })
            log(f"unjobs: {len(found)} в срезе {slug} стр. {page}")
            time.sleep(PAUSE)
            if 'rel="next"' not in body:
                break
    return list(items.values())


def detail_unjobs(item):
    for block in ld_blocks(get(item["url"])):
        if not isinstance(block, dict) or block.get("@type") != "JobPosting":
            continue
        org = block.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            item["company"] = org["name"]
        if block.get("datePosted"):
            item["published"] = block["datePosted"]
        loc = block.get("jobLocationType", "")
        if loc == "TELECOMMUTE":
            item["formats"] = item.get("formats") or "удалённо"
        salary = block.get("baseSalary")
        if isinstance(salary, dict):
            val = salary.get("value") or {}
            lo, hi = val.get("minValue"), val.get("maxValue")
            cur = salary.get("currency", "")
            parts = ([f"от {lo}"] if lo else []) + ([f"до {hi}"] if hi else [])
            if parts:
                item["salary"] = " ".join(parts) + f" {cur}".rstrip()
        return to_text(block.get("description", ""))
    return ""
