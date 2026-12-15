"""Общие хелперы сборщика: HTTP, HTML в текст, ld+json, зарплата hh"""
import html
import json
import re
import urllib.request

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
PAUSE = 1.5


def get(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "ignore")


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
