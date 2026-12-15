"""Общие хелперы сборщика: HTTP, HTML в текст, ld+json, зарплата hh"""
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
PAUSE = 1.5
MAX_BYTES = 5_000_000  # ответ больше 5 МБ не читаем: страница вакансии столько не весит


def http_url(url):
    """Адрес, если он http(s) с хостом, иначе пустая строка (file:, javascript:, data: и т.п. отбрасываем)"""
    url = str(url or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme.lower() in ("http", "https") and parts.netloc else ""


class _HttpOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Редиректы только на http(s): urllib сам по себе пустил бы и на ftp:"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not http_url(urllib.parse.urljoin(req.full_url, newurl)):
            raise urllib.error.HTTPError(newurl, code, "редирект не на http(s) отклонён", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# TLS по умолчанию: проверка сертификата и имени хоста как в urlopen
_OPENER = urllib.request.build_opener(_HttpOnlyRedirect)


def get(url):
    if not http_url(url):
        raise ValueError(f"адрес не http(s), пропускаю: {str(url)[:120]}")
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"}
    )
    with _OPENER.open(req, timeout=30) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        # сборщики ловят исключение и пишут его в лог вместе с источником
        raise ValueError(f"ответ больше 5 МБ, отброшен: {url[:120]}")
    return data.decode("utf-8", "ignore")


def to_text(raw):
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", raw or "")
    raw = re.sub(r"(?i)<li[^>]*>", "- ", raw)
    raw = html.unescape(re.sub(r"<[^>]+>", "", raw))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in raw.splitlines()]
    out, blank = [], False
    for ln in lines:
        if ln:
            out.append(ln)
            blank = False
        elif not blank and out:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def lux_state(page):
    m = re.search(
        r'<template[^>]*id="HH-Lux-InitialState"[^>]*>(.*?)</template>', page, re.S
    )
    return json.loads(html.unescape(m.group(1))) if m else {}


def money(comp):
    if not isinstance(comp, dict) or "noCompensation" in comp:
        return "не указана"
    lo, hi = comp.get("from"), comp.get("to")
    cur = comp.get("currencyCode") or comp.get("currency") or ""
    gross = comp.get("gross")
    parts = []
    if lo:
        parts.append(f"от {lo}")
    if hi:
        parts.append(f"до {hi}")
    if not parts:
        return json.dumps(comp, ensure_ascii=False)[:120]
    tail = " до вычета" if gross else (" на руки" if gross is False else "")
    return " ".join(parts) + f" {cur}{tail}".rstrip()


def ld_blocks(page):
    out = []
    for m in re.finditer(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S
    ):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            continue
    return out
