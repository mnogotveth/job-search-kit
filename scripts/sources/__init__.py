"""Реестр источников: ключ секции в config.json -> (сбор списка, чтение деталей).

fetch(cfg, log) возвращает список вакансий (source, id, title, company, salary,
city, published, url, иногда text). detail(item) возвращает текст вакансии и
дополняет поля item. Для Telegram, jsonld и rss детали не нужны, текст уже есть.
"""
from sources.careerspace import detail_careerspace, fetch_careerspace
from sources.getmatch import detail_getmatch, fetch_getmatch
from sources.flru import detail_flru, fetch_flru
from sources.freelanceru import detail_freelanceru, fetch_freelanceru
from sources.geekjob import detail_geekjob, fetch_geekjob
from sources.habr import detail_habr, fetch_habr
from sources.hh import detail_hh, fetch_hh
from sources.hirehi import detail_hirehi, fetch_hirehi
from sources.jobtoo import detail_jobtoo, fetch_jobtoo
from sources.jsonld import fetch_jsonld
from sources.kwork import detail_kwork, fetch_kwork
from sources.persmarket import detail_persmarket, fetch_persmarket
from sources.rss import fetch_rss
from sources.telegram import fetch_telegram
from sources.unjobs import detail_unjobs, fetch_unjobs
from sources.wellfound import detail_wellfound, fetch_wellfound
from sources.workaem import detail_workaem, fetch_workaem

SOURCES = {
    "hh": (fetch_hh, detail_hh),
    "hirehi": (fetch_hirehi, detail_hirehi),
    "habr": (fetch_habr, detail_habr),
    "getmatch": (fetch_getmatch, detail_getmatch),
    "persmarket": (fetch_persmarket, detail_persmarket),
    "unjobs": (fetch_unjobs, detail_unjobs),
    "geekjob": (fetch_geekjob, detail_geekjob),
    "workaem": (fetch_workaem, detail_workaem),
    "jobtoo": (fetch_jobtoo, detail_jobtoo),
    "careerspace": (fetch_careerspace, detail_careerspace),
    "wellfound": (fetch_wellfound, detail_wellfound),
    "kwork": (fetch_kwork, detail_kwork),
    "flru": (fetch_flru, detail_flru),
    "freelanceru": (fetch_freelanceru, detail_freelanceru),
    "telegram": (fetch_telegram, None),
    # общие сборщики для своих сайтов: секции "site_<домен>" и "rss_<домен>" с "use": "jsonld" / "rss".
    # Текст вакансии приходит сразу, детали не нужны
    "jsonld": (fetch_jsonld, None),
    "rss": (fetch_rss, None),
}

DETAILS = {key: detail for key, (_, detail) in SOURCES.items() if detail}
