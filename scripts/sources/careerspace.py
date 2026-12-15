"""careerspace.app: свежие вакансии из SSR-страниц (без API и query-строк)

robots.txt запрещает /api и любые URL с '?', а фильтры и пагинация сайта
работают только через них. Поэтому читаем то, что отдаётся сервером:
/jobs (8 самых новых) и публичные подборки /collection/<slug> (~10 карточек),
вытаскиваем window.__NUXT__ и фильтруем по названию. Детали: /job/<id>.
"""
import datetime as dt
import json
import re
import time

from common import PAUSE, get, to_text

BASE = "https://careerspace.app"
FORMATS = {"remote": "удалённо", "hybrid": "гибрид", "office": "офис"}
TOKEN = re.compile(
    r'"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?|[A-Za-z_$][\w$]*|\S', re.S
)


def _js_to_py(src, env):
    """Переводит JS-литерал из __NUXT__ (ключи без кавычек, переменные) в объект"""
    out, toks = [], TOKEN.findall(src)
    i = 0
    while i < len(toks):
        tok = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if tok[0] == '"':
            out.append(tok)
        elif tok[0].isdigit() or (tok[0] == "-" and len(tok) > 1):
            out.append(tok)
        elif tok[0].isalpha() or tok[0] in "_$":
            if nxt == ":" and out and out[-1] in ("{", ","):
                out.append(json.dumps(tok))
            elif tok == "void":
                out.append("null")
                i += 1
            elif tok in ("true", "false", "null"):
                out.append(tok)
            else:
                out.append(json.dumps(env.get(tok)))
        else:
            out.append(tok)
        i += 1
    return json.loads("".join(out))


def nuxt_state(page):
    start = page.find("window.__NUXT__=")
    script = page[start : page.find("</script>", start)] if start >= 0 else ""
    m = re.match(
        r"window\.__NUXT__=\(function\(([^)]*)\)\{return (.*)\}\((.*)\)\);?\s*$",
        script,
        re.S,
    )
    if not m:
        return {}
    names = [n for n in m.group(1).split(",") if n]
    args = _js_to_py("[" + m.group(3) + "]", {})
    return _js_to_py(m.group(2), dict(zip(names, args)))


def _salary(job):
    lo, hi = job.get("job_salary_from"), job.get("job_salary_to")
    cur = (job.get("job_salary_currency") or "").replace("RUB", "₽").replace("RUR", "₽")
    parts = ([f"от {lo}"] if lo else []) + ([f"до {hi}"] if hi else [])
    if not parts:
        return "не указана"
    tail = {"net": " на руки", "gross": " до вычета"}.get(job.get("salary_type") or "", "")
    return " ".join(parts) + f" {cur}{tail}".rstrip()


def _geo(job):
    """Города и страны: в карточке {cities, countries}, в деталях [{name, cities}]"""
    loc = job.get("locations") or {}
    if isinstance(loc, list):
        countries = [c.get("name", "") for c in loc]
        cities = [x.get("name", "") for c in loc for x in c.get("cities") or []]
    else:
        countries = [c.get("name", "") for c in loc.get("countries") or []]
        cities = [c.get("name", "") for c in loc.get("cities") or []]
    return cities, countries


def _place(job):
    cities, countries = _geo(job)
    fmt = [FORMATS.get(f, f) for f in job.get("job_format") or []]
    where = ", ".join(x for x in cities + countries if x)
    return "; ".join(x for x in (", ".join(fmt), where) if x)


def _foreign_only(job):
    """Только зарубежные страны без России и без удалёнки: явно не для резидента РФ"""
    countries = _geo(job)[1]
    return bool(countries) and "Россия" not in countries and "remote" not in (
        job.get("job_format") or []
    )


def _published(job):
    """В карточке даты нет, но hidden_at = публикация + 30 дней"""
    if job.get("published_at"):
        return job["published_at"]
    try:
        hidden = dt.datetime.fromisoformat(job["hidden_at"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""
    return (hidden - dt.timedelta(days=30)).date().isoformat()


def _hh_link(job):
    for contact in job.get("job_contacts") or []:
        value = contact.get("company_contact_value") or ""
        m = re.search(r"hh\.ru/vacancy/(\d+)", value)
        if m:
            return f"https://hh.ru/vacancy/{m.group(1)}"
    return ""


def _cards(state):
    """Карточки вакансий в любом месте __NUXT__ (store /jobs, data подборок)"""
    out = []

    def walk(node):
        if isinstance(node, dict):
            if "job_id" in node and "job_name" in node:
                out.append(node)
                return
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for val in node:
                walk(val)

    walk(state)
    return out


def fetch_careerspace(cfg, log):
    paths = cfg.get("paths", ["/jobs"])
    include = re.compile(cfg.get("title_re", "python|django|fastapi|backend|бэкенд|бекенд"), re.I)
    items = {}
    for path in paths:
        try:
            jobs = _cards(nuxt_state(get(BASE + path)))
        except Exception as exc:
            log(f"careerspace: ошибка {path}: {exc}")
            continue
        hits = 0
        for job in jobs:
            title = job.get("job_name", "")
            if not include.search(title) or _foreign_only(job) or job.get("is_archive"):
                continue
            jid = str(job["job_id"])
            items[jid] = {
                "source": "careerspace",
                "id": jid,
                "title": title,
                "company": (job.get("company") or {}).get("company_name", ""),
                "salary": _salary(job),
                "city": _place(job),
                "published": _published(job),
                "url": f"{BASE}/job/{jid}",
            }
            if _hh_link(job):
                items[jid]["hh_url"] = _hh_link(job)
            hits += 1
        log(f"careerspace: {path}: {len(jobs)} карточек, подошло {hits}")
        time.sleep(PAUSE)
    return list(items.values())


def detail_careerspace(item):
    data = nuxt_state(get(item["url"])).get("data") or []
    job = next(
        (d["jobDetailInfo"] for d in data if isinstance(d, dict) and d.get("jobDetailInfo")), {}
    )
    if not job:
        return ""
    item["company"] = (job.get("company") or {}).get("company_name", "") or item.get("company", "")
    if _salary(job) != "не указана":
        item["salary"] = _salary(job)
    item["published"] = _published(job) or item.get("published", "")
    item["formats"] = ", ".join(FORMATS.get(f, f) for f in job.get("job_format") or [])
    item["city"] = _place(job) or item.get("city", "")
    item["experience"] = str(job.get("job_level") or "")
    item["skills"] = ", ".join(
        x.get("name", "") for x in (job.get("functions") or []) + (job.get("subfunctions") or [])
    )
    if _hh_link(job):
        item["hh_url"] = _hh_link(job)
    return to_text(job.get("job_description", ""))
