"""wellfound.com: удалённые вакансии по ролям из SEO-страниц /role/r/<role>

Список: __NEXT_DATA__ -> apolloState (JobListingSearchResult + StartupResult),
20 компаний на страницу, порядок не по дате, поэтому листаем несколько страниц
и режем по liveStartAt. Детали: /jobs/<id>-<slug>, JSON-LD JobPosting с
applicantLocationRequirements (точнее, чем список в выдаче).
"""
import datetime as dt
import json
import re
import time

from common import PAUSE, get, ld_blocks, to_text

BASE = "https://wellfound.com"
# что считаем доступным для кандидата из России
ALLOW = r"russia|росси|worldwide|anywhere|global|^remote$|cis\b|снг"


def next_data(page):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    return json.loads(m.group(1)) if m else {}


def _open_for(names, allow):
    """None: ограничений нет; True: есть подходящая страна/регион; False: только чужие"""
    names = [n for n in names or [] if n]
    if not names:
        return None
    return any(allow.search(n) for n in names)


def _place(job):
    kind = (job.get("remoteConfig") or {}).get("kind") or ("REMOTE" if job.get("remote") else "")
    parts = [{"REMOTE": "удалённо", "ONSITE_OR_REMOTE": "офис или удалённо", "ONSITE": "офис"}.get(kind, kind)]
    accepted = job.get("acceptedRemoteLocationNames") or []
    parts.append("берут из: " + ", ".join(accepted) if accepted else "берут из: не указано")
    if job.get("locationNames"):
        parts.append("офис: " + ", ".join(job["locationNames"][:4]))
    return "; ".join(p for p in parts if p)


def fetch_wellfound(cfg, log):
    roles = cfg.get("roles", ["python-developer"])
    pages = int(cfg.get("pages", 3))
    max_age = int(cfg.get("max_age_days", 14))
    allow = re.compile(cfg.get("allow_re", ALLOW), re.I)
    title_re = re.compile(cfg["title_re"], re.I) if cfg.get("title_re") else None
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max_age)
    items, stats = {}, {"old": 0, "restricted": 0, "onsite": 0, "title": 0}
    for role in roles:
        for page_no in range(1, pages + 1):
            url = f"{BASE}/role/r/{role}" + (f"?page={page_no}" if page_no > 1 else "")
            try:
                data = next_data(get(url))["props"]["pageProps"]["apolloState"]["data"]
            except Exception as exc:
                log(f"wellfound: ошибка {url}: {exc}")
                break
            listed = 0
            for key, startup in data.items():
                if not key.startswith("StartupResult:"):
                    continue
                for ref in startup.get("highlightedJobListings") or []:
                    job = data.get(ref.get("__ref", ""), {})
                    if not job.get("id"):
                        continue
                    listed += 1
                    posted = dt.datetime.fromtimestamp(job.get("liveStartAt") or 0, dt.timezone.utc)
                    if posted < since:
                        stats["old"] += 1
                        continue
                    if title_re and not title_re.search(job.get("title", "")):
                        stats["title"] += 1
                        continue
                    kind = (job.get("remoteConfig") or {}).get("kind")
                    if kind == "ONSITE" or job.get("remote") is False:
                        stats["onsite"] += 1
                        continue
                    if _open_for(job.get("acceptedRemoteLocationNames"), allow) is False:
                        stats["restricted"] += 1
                        continue
                    comp = (job.get("compensation") or "").strip()
                    comp = re.sub(r"\s*•?\s*No equity\s*$", "", comp).strip(" •")
                    if comp and not re.search(r"[$€£₹]|\d+k", comp):
                        comp = f"не указана (доля {comp})"
                    items[job["id"]] = {
                        "source": "wellfound",
                        "id": job["id"],
                        "title": job.get("title", ""),
                        "company": startup.get("name", ""),
                        "salary": comp or "не указана",
                        "city": _place(job),
                        "published": posted.date().isoformat(),
                        "url": f"{BASE}/jobs/{job['id']}-{job.get('slug', '')}",
                    }
                    if job.get("yearsExperienceMin") is not None:
                        items[job["id"]]["experience"] = f"от {job['yearsExperienceMin']} лет"
            log(f"wellfound: {role} стр.{page_no}: {listed} в выдаче, всего отобрано {len(items)}")
            time.sleep(PAUSE)
            if not listed:
                break
    result = list(items.values())
    if cfg.get("check_details", True):
        # в выдаче страны часто не указаны, а в JobPosting есть: проверяем и
        # сразу кладём текст, чтобы коллектору не ходить второй раз
        checked = []
        for item in result:
            try:
                item["text"] = detail_wellfound(item, cfg.get("allow_re", ALLOW))
            except Exception as exc:
                log(f"wellfound {item['id']}: детали не получены: {exc}")
                checked.append(item)
                continue
            finally:
                time.sleep(PAUSE)
            if item.get("restricted"):
                stats["restricted"] += 1
                continue
            checked.append(item)
        result = checked
    log(f"wellfound: отсеяно {stats}, осталось {len(result)}")
    return result


def _obj(value):
    """В ld+json поле бывает и объектом, и строкой: строку считаем пустым объектом"""
    return value if isinstance(value, dict) else {}


def detail_wellfound(item, allow_re=ALLOW):
    for block in ld_blocks(get(item["url"])):
        if not isinstance(block, dict) or block.get("@type") != "JobPosting":
            continue
        org = _obj(block.get("hiringOrganization"))
        item["company"] = org.get("name", "") or item.get("company", "")
        item["published"] = block.get("datePosted", "") or item.get("published", "")
        item["formats"] = ", ".join(
            x for x in (block.get("jobLocationType", ""), block.get("employmentType", "")) if x
        )
        months = _obj(block.get("experienceRequirements")).get("monthsOfExperience")
        if months is not None:
            item["experience"] = f"от {round(months / 12, 1):g} лет"
        pay = _obj(block.get("baseSalary"))
        val = _obj(pay.get("value"))
        if val.get("minValue") or val.get("maxValue"):
            lo, hi = val.get("minValue"), val.get("maxValue")
            rng = " - ".join(f"{int(x):,}".replace(",", " ") for x in (lo, hi) if x)
            item["salary"] = f"{rng} {pay.get('currency', '')}/{(val.get('unitText') or '').lower()}".strip()
        reqs = block.get("applicantLocationRequirements") or []
        if not isinstance(reqs, list):
            reqs = [reqs]
        req = [r.get("name", "") if isinstance(r, dict) else str(r) for r in reqs]
        req = [r for r in req if r]
        if req:
            item["city"] = re.sub(r"берут из: [^;]*", "берут из: " + ", ".join(req), item.get("city", ""))
            if "берут из" not in item["city"]:
                item["city"] = (item["city"] + "; берут из: " + ", ".join(req)).strip("; ")
            if _open_for(req, re.compile(allow_re, re.I)) is False:
                item["restricted"] = ", ".join(req)
        return to_text(block.get("description", ""))
    return ""
