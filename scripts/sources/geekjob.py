"""geekjob.ru: свежие вакансии с главной страницы (24 последних, все направления)

Поиск /vacancies?qs=... рисуется в браузере из /json/find/vacancy, а /json/ и /rest/
закрыты в robots.txt, sitemap.xml заброшен с 2020 года. Поэтому список берём с главной
(серверный HTML, 24 последних вакансии, это примерно 3-4 дня), фильтруем по названию,
детали читаем со страницы /vacancy/<id> (JobPosting в ld+json + шапка HTML).
"""
import datetime as dt
import html
import re
import time

from common import get, to_text, ld_blocks, PAUSE

BASE = "https://geekjob.ru"


def _clean(raw):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).strip()


def fetch_geekjob(cfg, log):
    title_re = re.compile(cfg["title_re"], re.I) if cfg.get("title_re") else None
    try:
        page = get(BASE + "/")
    except Exception as exc:
        log(f"geekjob: ошибка главной: {exc}")
        return []
    time.sleep(PAUSE)
    items, total = {}, 0
    for card in page.split('<li class="collection-item avatar">')[1:]:
        m = re.search(r'href="/vacancy/([0-9a-f]{24})"', card)
        if not m:
            continue
        total += 1
        vid = m.group(1)
        title = _clean((re.search(r'class="title[^"]*">(.*?)</a>', card, re.S) or [None, ""])[1])
        if title_re and not title_re.search(title):
            continue
        company = _clean((re.search(r'company-name"><a[^>]*>(.*?)</a>', card, re.S) or [None, ""])[1])
        salary = _clean((re.search(r'class="badge[^"]*">(.*?)</span>', card, re.S) or [None, ""])[1])
        # id это MongoDB ObjectId: первые 8 hex-цифр это время создания
        created = dt.datetime.fromtimestamp(int(vid[:8], 16), dt.timezone.utc).date().isoformat()
        items[vid] = {
            "source": "geekjob",
            "id": vid,
            "title": title,
            "company": company,
            "salary": salary if re.search(r"\d", salary) else "не указана",
            "city": "",
            "published": created,
            "url": f"{BASE}/vacancy/{vid}",
        }
    log(f"geekjob: {total} на главной, {len(items)} после фильтра по названию")
    return list(items.values())


def detail_geekjob(item):
    page = get(item["url"])

    def div(cls):
        m = re.search(rf'<(?:div|span) class="{cls}">(.*?)</(?:div|span)>', page, re.S)
        return m.group(1) if m else ""

    jobinfo = [ln.strip() for ln in to_text(div("jobformat")).splitlines() if ln.strip()]
    if jobinfo:
        item["formats"] = jobinfo[0].replace(" • ", ", ")
        exp = [ln for ln in jobinfo if ln.lower().startswith("опыт")]
        if exp:
            item["experience"] = exp[0]
    grade = _clean(div("category"))
    if grade:
        item["experience"] = (grade.replace(" • ", ", ") + "; " + item.get("experience", "")).strip("; ")
    salary = _clean(div("salary"))
    if re.search(r"\d", salary):
        item["salary"] = salary
    tags = _clean(div("tags"))
    if tags:
        item["skills"] = tags.replace(" • ", ", ")
    city = _clean(div("location"))
    for block in ld_blocks(page):
        if not isinstance(block, dict) or block.get("@type") != "JobPosting":
            continue
        org = block.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            item["company"] = org["name"]
        if block.get("datePosted"):
            item["published"] = block["datePosted"]
        addr = ((block.get("jobLocation") or {}).get("address") or {}) if isinstance(block.get("jobLocation"), dict) else {}
        # у удалённых вакансий в ld+json часто стоит Москва по умолчанию
        remote = "удал" in item.get("formats", "").lower()
        item["city"] = city or ("" if remote else addr.get("addressLocality", ""))
        return to_text(block.get("description", ""))
    item["city"] = city
    desc = re.search(r'<div id="vacancy-description">(.*?)</div>\s*</div>', page, re.S)
    return to_text(desc.group(1)) if desc else ""
