"""JobToo (jobtoo.ru): агрегатор карьерных сайтов компаний, Expo/React Native.

Поиска на страницах нет (лента ходит в /api/db.php с ключом, /api/ закрыт в
robots.txt). Поэтому список берём из sitemap вакансий: один XML на все ~11 тыс.
вакансий, у каждой адрес-транслит заголовка и lastmod (дата последней проверки,
не публикации). Фильтруем по слову в адресе и свежести lastmod.
Дополнительно можно читать подборки /vakansii/<роль>-<город> (ld+json ItemList,
до 30 штук, с нормальными заголовками).
Текст: страница вакансии, ld+json JobPosting (description обрезан ~1500 знаков)
плюс ссылка на оригинал на сайте компании.
"""
import datetime as dt
import html
import json
import re
import time

from common import PAUSE, get, http_url, ld_blocks, site_url_ok, to_text

# ссылки из config.json открываем только на этом сайте: секцию не направить на 127.0.0.1 или в локальную сеть
SITES = ("jobtoo.ru",)

ID_RE = re.compile(r"-([0-9a-f]{8})$")


def slug_title(url):
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    slug = ID_RE.sub("", slug)
    return slug.replace("-", " ")


def fetch_jobtoo(cfg, log):
    items = {}
    since = (dt.date.today() - dt.timedelta(days=cfg.get("days", 3))).isoformat()
    slug_rx = re.compile(cfg.get("slug_include", "python"), re.I)

    if cfg.get("sitemap") and not site_url_ok(cfg["sitemap"], SITES):
        log(f"jobtoo: пропускаю sitemap {str(cfg['sitemap'])[:120]}: подходят только ссылки https://jobtoo.ru/...")
    elif cfg.get("sitemap"):
        try:
            xml = get(cfg["sitemap"])
        except Exception as exc:
            log(f"jobtoo: ошибка sitemap: {exc}")
            xml = ""
        total = 0
        for url, lastmod in re.findall(
            r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", xml
        ):
            total += 1
            url = http_url(url)
            m = ID_RE.search(url)
            slug = url.rsplit("/", 1)[-1]
            if not m or lastmod[:10] < since or not slug_rx.search(slug):
                continue
            items[m.group(1)] = {
                "source": "jobtoo",
                "id": m.group(1),
                # настоящий заголовок подставит detail_jobtoo
                "title": slug_title(url),
                "company": "",
                "salary": "не указана",
                "city": "",
                "published": "",
                "url": url,
            }
        log(f"jobtoo: sitemap {total} вакансий, по словам и свежести {len(items)}")
        time.sleep(PAUSE)

    page_rx = re.compile(cfg.get("page_include", "python"), re.I)
    for page_url in cfg.get("pages", []):
        if not site_url_ok(page_url, SITES):
            log(f"jobtoo: пропускаю {str(page_url)[:120]}: подходят только ссылки https://jobtoo.ru/...")
            continue
        try:
            page = get(page_url)
        except Exception as exc:
            log(f"jobtoo: ошибка {page_url}: {exc}")
            continue
        added = 0
        for block in ld_blocks(page):
            if block.get("@type") != "ItemList":
                continue
            for el in block.get("itemListElement", []):
                # адрес из ld+json чужой страницы: только http(s)
                url, name = http_url(el.get("url")), html.unescape(el.get("name", ""))
                m = ID_RE.search(url)
                if not m or not page_rx.search(name):
                    continue
                if m.group(1) in items:
                    items[m.group(1)]["title"] = name
                    continue
                items[m.group(1)] = {
                    "source": "jobtoo",
                    "id": m.group(1),
                    "title": name,
                    "company": "",
                    "salary": "не указана",
                    "city": "",
                    "published": "",
                    "url": url,
                }
                added += 1
        log(f"jobtoo: {page_url.rsplit('/', 1)[-1]} +{added}")
        time.sleep(PAUSE)
    return list(items.values())


def detail_jobtoo(item):
    page = get(item["url"])
    facts = {
        to_text(k): to_text(v)
        for k, v in re.findall(r"<li><b>(.*?)</b><span>(.*?)</span></li>", page, re.S)
    }
    text = ""
    for block in ld_blocks(page):
        if block.get("@type") != "JobPosting":
            continue
        if block.get("title"):
            item["title"] = html.unescape(block["title"])
        org = block.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            item["company"] = org["name"]
        item["published"] = block.get("datePosted", "") or item.get("published", "")
        addr = ((block.get("jobLocation") or {}).get("address") or {})
        if isinstance(addr, dict) and addr.get("addressLocality"):
            item["city"] = addr["addressLocality"]
        if block.get("jobLocationType") == "TELECOMMUTE":
            item["formats"] = "удалённо"
        salary = block.get("baseSalary")
        if salary:
            item["salary"] = json.dumps(salary, ensure_ascii=False)[:200]
        desc = block.get("description", "")
        # иногда вместо текста мусор из вёрстки (svg path)
        if not desc.lstrip().startswith("<path"):
            text = to_text(desc)
        break
    if not item.get("city") and facts.get("Город"):
        item["city"] = facts["Город"]
    if facts.get("Зарплата") and item.get("salary") in ("", "не указана"):
        item["salary"] = facts["Зарплата"]
    if facts.get("Формат"):
        item["formats"] = facts["Формат"]
    if facts.get("Уровень"):
        item["experience"] = facts["Уровень"]
    if facts.get("Опыт"):
        item["experience"] = facts["Опыт"]
    orig = re.search(r'<a href="(https?://[^"]+)"[^>]*>Вакансия на сайте компании', page)
    if orig:
        item["original_url"] = html.unescape(orig.group(1))
        text = (text + "\n\n" if text else "") + f"Оригинал: {item['original_url']}"
    return text
