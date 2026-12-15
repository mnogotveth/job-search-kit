"""Workaem (www.workaem.com): IT-агрегатор, Next.js.

Список: страница /jobs?<фильтры>. В HTML есть ld+json ItemList (ссылки) и
RSC-пейлоад self.__next_f с массивом jobs (дата, формат, грейд, зарплата).
Полный текст: ld+json JobPosting на странице вакансии.
/api/ закрыт в robots.txt, его не трогаем.
"""
import json
import re
import time
import urllib.parse

from common import PAUSE, get, http_url, ld_blocks, to_text

BASE = "https://www.workaem.com"
TITLE_PATTERNS = ["python", "django", "fastapi", "backend", "back-end", "бэкенд", "бекенд", "питон"]

FORMATS = {"remote": "удалённо", "office": "офис", "hybrid": "гибрид"}


def rsc_text(page):
    out = []
    for chunk in re.findall(r"self\.__next_f\.push\((\[.*?\])\)</script>", page, re.S):
        try:
            arr = json.loads(chunk)
        except ValueError:
            continue
        if len(arr) > 1 and isinstance(arr[1], str):
            out.append(arr[1])
    return "".join(out)


def rsc_jobs(page):
    text = rsc_text(page)
    pos = text.find('{"jobs":[')
    if pos < 0:
        return [], 0
    obj, _ = json.JSONDecoder().raw_decode(text, pos)
    return obj.get("jobs") or [], obj.get("total") or 0


def short_id(job_id):
    return job_id.replace("-", "")[:12]


def wa_money(lo, hi, cur):
    parts = []
    if lo:
        parts.append(f"от {lo}")
    if hi:
        parts.append(f"до {hi}")
    if not parts:
        return "не указана"
    return " ".join(parts) + (f" {cur}" if cur else "")


def query_url(params, page):
    q = {}
    for key, val in params.items():
        q[key] = json.dumps(val, ensure_ascii=False) if isinstance(val, list) else val
    if page > 1:
        q["page"] = str(page)
    return f"{BASE}/jobs?" + urllib.parse.urlencode(q)


def fetch_workaem(cfg, log):
    items = {}
    skip = set(cfg.get("skip_origins") or [])
    for params in cfg.get("queries", []):
        for page_no in range(1, cfg.get("max_pages", 3) + 1):
            url = query_url(params, page_no)
            try:
                page = get(url)
            except Exception as exc:
                log(f"workaem: ошибка {url}: {exc}")
                break
            links = {}
            for block in ld_blocks(page):
                if block.get("@type") == "ItemList":
                    for el in block.get("itemListElement", []):
                        # адрес из ld+json чужой страницы: только http(s)
                        link = http_url(el.get("url"))
                        if link:
                            links[link.rsplit("-", 1)[-1]] = link
            jobs, total = rsc_jobs(page)
            for job in jobs:
                sid = short_id(job.get("id", ""))
                if not sid or sid not in links or job.get("source") in skip:
                    continue
                fmt = job.get("work_format") or ""
                items[sid] = {
                    "source": "workaem",
                    "id": sid,
                    "title": job.get("title", ""),
                    "company": job.get("company") or "",
                    "salary": wa_money(job.get("salary_min"), job.get("salary_max"),
                                       job.get("salary_currency")),
                    "city": job.get("location") or job.get("country") or "",
                    "published": job.get("created_at") or "",
                    "url": links[sid],
                    "formats": FORMATS.get(fmt, fmt),
                    "experience": job.get("experience") or "",
                    "skills": ", ".join(job.get("tags") or []),
                    "origin": job.get("source") or "",  # hh, telegram, company, habr...
                }
            time.sleep(PAUSE)
            log(f"workaem: стр. {page_no}, {len(jobs)} из {total} по {params.get('work_format') or params.get('location')}")
            if page_no * 20 >= total or not jobs:
                break
    return list(items.values())


def detail_workaem(item):
    for block in ld_blocks(get(item["url"])):
        if block.get("@type") != "JobPosting":
            continue
        org = block.get("hiringOrganization") or {}
        if isinstance(org, dict) and org.get("name"):
            item["company"] = org["name"]
        if block.get("datePosted"):
            item["published"] = block["datePosted"]
        if block.get("jobLocationType") == "TELECOMMUTE":
            item["formats"] = "удалённо"
        salary = block.get("baseSalary")
        if isinstance(salary, dict):
            val = salary.get("value") or {}
            if isinstance(val, dict):
                item["salary"] = wa_money(val.get("minValue"), val.get("maxValue"),
                                          salary.get("currency"))
        return to_text(block.get("description", ""))
    return ""
