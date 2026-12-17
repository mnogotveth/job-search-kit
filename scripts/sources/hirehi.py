"""hirehi.ru: ItemList в ld+json на странице поиска, JobPosting на странице вакансии"""
import html
import json
import re
import time

from common import PAUSE, get, http_url, ld_blocks, site_url_ok, to_text

# ссылки из config.json открываем только на этом сайте: секцию не направить на 127.0.0.1 или в локальную сеть
SITES = ("hirehi.ru",)


def fetch_hirehi(cfg, log):
    # подборки вида /remote-python-jobs: ?search= закрыт в robots.txt, ?page= открыт
    items = {}
    pages = int(cfg.get("pages", 1))
    own = []
    for u in cfg.get("urls", []):
        if site_url_ok(u, SITES):
            own.append(u)
        else:
            log(f"hirehi: пропускаю {str(u)[:120]}: подходят только ссылки https://hirehi.ru/...")
    urls = [u + (f"?page={n}" if n > 1 else "") for u in own for n in range(1, pages + 1)]
    for url in urls:
        before = len(items)
        try:
            page = get(url)
        except Exception as exc:
            log(f"hirehi: ошибка {url}: {exc}")
            continue
        for block in ld_blocks(page):
            if block.get("@type") != "ItemList":
                continue
            for el in block.get("itemListElement", []):
                # адрес из ld+json чужой страницы: только http(s)
                link = http_url(el.get("url"))
                m = re.search(r"-(\d+)$", link)
                if not m:
                    continue
                items[m.group(1)] = {
                    "source": "hirehi",
                    "id": m.group(1),
                    "title": html.unescape(el.get("name", "")),
                    "company": "",
                    "salary": "не указана",
                    "city": "",
                    "published": "",
                    "url": link,
                }
        log(f"hirehi: +{len(items) - before} новых id с {url}")
        time.sleep(PAUSE)
    return list(items.values())


def detail_hirehi(item):
    for block in ld_blocks(get(item["url"])):
        if block.get("@type") != "JobPosting":
            continue
        org = block.get("hiringOrganization") or {}
        item["company"] = org.get("name", "") if isinstance(org, dict) else ""
        item["published"] = block.get("datePosted", "")
        item["formats"] = block.get("jobLocationType", "")
        salary = block.get("baseSalary")
        if salary:
            item["salary"] = json.dumps(salary, ensure_ascii=False)[:200]
        return to_text(block.get("description", ""))
    return ""
