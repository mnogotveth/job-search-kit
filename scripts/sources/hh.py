"""hh.ru: страница поиска и страницы вакансий (состояние HH-Lux-InitialState)"""
import time
import urllib.parse

from common import PAUSE, get, lux_state, money, to_text


def fetch_hh(cfg, log):
    items = {}
    for params in cfg.get("queries", []):
        url = "https://hh.ru/search/vacancy?" + urllib.parse.urlencode(params)
        try:
            state = lux_state(get(url))
        except Exception as exc:
            log(f"hh: ошибка поиска {url}: {exc}")
            continue
        found = state.get("vacancySearchResult", {}).get("vacancies", [])
        log(f"hh: {len(found)} в выдаче {params}")
        for v in found:
            vid = str(v.get("vacancyId"))
            items[vid] = {
                "source": "hh",
                "id": vid,
                "title": v.get("name", ""),
                "company": (v.get("company") or {}).get("visibleName", ""),
                "salary": money(v.get("compensation")),
                "city": (v.get("area") or {}).get("name", ""),
                "published": (v.get("publicationTime") or {}).get("$", ""),
                "url": f"https://hh.ru/vacancy/{vid}",
                "letter_required": bool(v.get("@responseLetterRequired")),
            }
        time.sleep(PAUSE)
    return list(items.values())


def detail_hh(item):
    vac = (
        lux_state(get(item["url"]))
        .get("vacancyView", {})
        .get("vacancyFull", {})
        .get("vacancy", {})
    )
    skills = vac.get("keySkills") or []
    if isinstance(skills, dict):
        skills = skills.get("keySkill", [])
    item["experience"] = vac.get("workExperience", "")
    item["formats"] = ", ".join(vac.get("workFormats") or [])
    item["skills"] = ", ".join(str(s) for s in skills)
    if vac.get("compensation"):
        item["salary"] = money(vac["compensation"])
    return to_text(vac.get("description", ""))
