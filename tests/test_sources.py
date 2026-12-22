"""Тесты редактора источников: разбор JSON-LD и RSS/Atom, фильтры словами, проверка секций config.json,
защита от SSRF (адреса, редиректы, hh.ru и kwork.ru). Сеть не нужна.

Поддельный сайт поднимается на 127.0.0.1. Обычный код такие адреса не открывает, поэтому тест
выставляет переменную окружения JOBSEARCH_TEST_ALLOW_LOOPBACK=127.0.0.1:<порт> (тестовый хук
в scripts/common.py): она разрешает ровно этот loopback-адрес с этим портом и только на время теста.
Запуск: python3 -m unittest"""
import json
import os
import pathlib
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import common  # noqa: E402
import srcedit  # noqa: E402
import web  # noqa: E402
from sources import hirehi, jsonld, rss, telegram  # noqa: E402

POSTING = {
    "@context": "https://schema.org", "@type": "JobPosting",
    "title": "Python-разработчик (Django)", "url": "/vacancy/101",
    "identifier": {"@type": "PropertyValue", "name": "Пример", "value": "101"},
    "hiringOrganization": {"@type": "Organization", "name": "Пример Софт"},
    "baseSalary": {"@type": "MonetaryAmount", "currency": "RUB",
                   "value": {"@type": "QuantitativeValue", "minValue": 150000, "maxValue": 250000, "unitText": "MONTH"}},
    "jobLocation": {"@type": "Place", "address": {"@type": "PostalAddress", "addressLocality": "Казань"}},
    "jobLocationType": "TELECOMMUTE", "employmentType": "FULL_TIME", "datePosted": "2026-12-14",
    "description": "<p>Пишем <b>бэкенд</b> на Django.</p><ul><li>PostgreSQL</li></ul>",
}


def page_with(*blocks, extra=""):
    scripts = "".join(f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)}</script>'
                      for b in blocks)
    return f"<html><head>{scripts}</head><body>{extra}</body></html>"


class TestJsonLd(unittest.TestCase):
    base = "https://jobs.example.com/search?q=python"

    def items(self, page):
        return jsonld.page_postings(page, self.base, "site-jobs.example.com", fallback_url=self.base)[0]

    def test_single(self):
        [item] = self.items(page_with(POSTING))
        self.assertEqual(item["title"], "Python-разработчик (Django)")
        self.assertEqual(item["company"], "Пример Софт")
        self.assertEqual(item["salary"], "от 150 000 до 250 000 ₽ в месяц")
        self.assertEqual(item["city"], "Казань")
        self.assertEqual(item["formats"], "удалёнка, полная занятость")
        self.assertEqual(item["published"], "2026-12-14")
        self.assertEqual(item["url"], "https://jobs.example.com/vacancy/101")
        self.assertEqual(item["id"], "101")
        self.assertEqual(item["source"], "site-jobs.example.com")
        self.assertIn("бэкенд на Django", item["text"])
        self.assertIn("- PostgreSQL", item["text"])

    def test_array_graph_itemlist(self):
        second = {**POSTING, "title": "Backend Python", "url": "https://jobs.example.com/vacancy/102", "identifier": "102"}
        self.assertEqual(len(self.items(page_with([POSTING, second]))), 2)
        graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage", "name": "Поиск"}, POSTING, second]}
        self.assertEqual([i["id"] for i in self.items(page_with(graph))], ["101", "102"])
        item_list = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "item": POSTING},
            {"@type": "ListItem", "position": 2, "item": second}]}
        self.assertEqual(len(self.items(page_with(item_list))), 2)
        # ItemList только со ссылками: вакансий нет, но ссылки идут в обход страниц
        links_only = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "url": "https://jobs.example.com/vacancy/7"}]}
        items, links = jsonld.page_postings(page_with(links_only), self.base, "s")
        self.assertEqual(items, [])
        self.assertEqual(links, ["https://jobs.example.com/vacancy/7"])

    def test_type_variants_and_dupes(self):
        p = {**POSTING, "@type": ["JobPosting"]}
        self.assertEqual(len(self.items(page_with(p, p))), 1)  # повтор по id не берём
        p2 = {**POSTING, "@type": "http://schema.org/JobPosting"}
        self.assertEqual(len(self.items(page_with(p2))), 1)

    def test_crooked_json(self):
        crooked = '{"@type": "JobPosting", "title": "без закрывающей скобки"'
        items = self.items(page_with(crooked, "[1, 2,]", POSTING))
        self.assertEqual([i["id"] for i in items], ["101"])
        self.assertEqual(self.items(page_with(crooked)), [])
        # одинарные кавычки в type и обёртка комментарием
        page = "<script type='application/ld+json'><!--" + json.dumps(POSTING) + "--></script>"
        self.assertEqual(len(self.items(page)), 1)

    def test_salary_forms(self):
        s = jsonld.salary_text
        self.assertEqual(s({"currency": "RUB", "value": 200000}), "200 000 ₽")
        self.assertEqual(s({"currency": "RUB", "value": {"value": "180000", "unitText": "MONTH"}}), "180 000 ₽ в месяц")
        self.assertEqual(s({"currency": "USD", "value": {"minValue": 40, "unitText": "HOUR"}}), "от 40 $ в час")
        self.assertEqual(s({"currency": "EUR", "value": {"maxValue": 5000.5}}), "до 5000.5 €")
        self.assertEqual(s({"minValue": 100000, "maxValue": 100000, "currency": "RUB"}), "от 100 000 ₽")
        self.assertEqual(s([{"currency": "KZT", "value": 500000}]), "500 000 ₸")
        self.assertEqual(s("150000"), "150 000")
        self.assertEqual(s({"currency": "RUB", "value": {"unitText": "MONTH"}}), "")
        self.assertEqual(s(None), "")
        self.assertEqual(s(True), "")

    def test_telecommute(self):
        self.assertTrue(jsonld.is_remote({"jobLocationType": ["TELECOMMUTE"]}))
        self.assertTrue(jsonld.is_remote({"jobLocationType": "telecommute"}))
        self.assertFalse(jsonld.is_remote({"jobLocationType": "ONSITE"}))
        self.assertFalse(jsonld.is_remote({}))
        [item] = self.items(page_with({**POSTING, "jobLocationType": None, "employmentType": ["PART_TIME", "CONTRACTOR"]}))
        self.assertEqual(item["formats"], "частичная занятость, проектная работа")

    def test_bad_urls_dropped(self):
        bad = {**POSTING, "url": "javascript:alert(1)"}
        self.assertIsNone(jsonld.posting_item(bad, self.base, "s"))
        item = jsonld.posting_item(bad, self.base, "s", fallback_url="https://jobs.example.com/vacancy/5")
        self.assertEqual(item["url"], "https://jobs.example.com/vacancy/5")
        self.assertIsNone(jsonld.posting_item({**POSTING, "url": "data:text/html,x"}, self.base, "s"))
        self.assertIsNone(jsonld.posting_item({**POSTING, "title": ""}, self.base, "s"))

    def test_identifier(self):
        item = jsonld.posting_item({**POSTING, "identifier": "a/b c"}, self.base, "s")
        self.assertRegex(item["id"], r"^[0-9a-f]{12}$")
        self.assertEqual(item["id"], common.url_hash("https://jobs.example.com/vacancy/101"))
        # identifier не из адреса (может быть id компании): id это хеш адреса
        item = jsonld.posting_item({**POSTING, "identifier": 555}, self.base, "s")
        self.assertEqual(item["id"], common.url_hash("https://jobs.example.com/vacancy/101"))
        item = jsonld.posting_item({**POSTING, "identifier": 555, "url": "/vacancy/python-dev-555"}, self.base, "s")
        self.assertEqual(item["id"], "555")
        item = jsonld.posting_item({**POSTING, "identifier": "555", "url": "/job?id=555&utm=x"}, self.base, "s")
        self.assertEqual(item["id"], "555")
        item = jsonld.posting_item({**POSTING, "identifier": "101", "url": "/vacancy/101.html"}, self.base, "s")
        self.assertEqual(item["id"], "101")
        item = jsonld.posting_item({**POSTING, "identifier": "1", "url": "/vacancy/101"}, self.base, "s")
        self.assertNotEqual(item["id"], "1")
        # без своей ссылки и id: у разных вакансий одной страницы разные id
        a = jsonld.posting_item({**POSTING, "url": None, "identifier": None}, self.base, "s", fallback_url=self.base)
        b = jsonld.posting_item({**POSTING, "url": None, "identifier": None, "title": "Другая"}, self.base, "s", fallback_url=self.base)
        self.assertNotEqual(a["id"], b["id"])

    def test_escaped_description(self):
        [item] = self.items(page_with({**POSTING, "description": "&lt;p&gt;Удалёнка &amp;amp; гибкий график&lt;/p&gt;"}))
        self.assertNotIn("<p>", item["text"])
        self.assertIn("Удалёнка", item["text"])

    def test_vacancy_links(self):
        html = ('<a href="/vacancy/1">Один</a><a href="https://jobs.example.com/vacancy/2#top">Два</a>'
                '<a href="https://evil.example.org/vacancy/3">Чужой</a><a href="javascript:alert(1)">x</a>'
                '<a href="/about">О нас</a><a href="/vacancy/1">Повтор</a><a href="https://www.jobs.example.com/jobs/9">www</a>')
        links = jsonld.vacancy_links(html, self.base, "/vacancy/")
        self.assertEqual(links, ["https://jobs.example.com/vacancy/1", "https://jobs.example.com/vacancy/2"])
        # без шаблона берём похожие пути: /vacancy/, /jobs/ и т.п.
        auto = jsonld.vacancy_links(html, self.base)
        self.assertIn("https://www.jobs.example.com/jobs/9", auto)
        self.assertNotIn("https://jobs.example.com/about", auto)

    def test_collect_links_mode(self):
        pages = {
            self.base: '<a href="/vacancy/1">a</a><a href="/vacancy/2">b</a><a href="/vacancy/3">c</a>',
            "https://jobs.example.com/vacancy/1": page_with({**POSTING, "url": None, "identifier": "x1"}),
            "https://jobs.example.com/vacancy/2": "<html>без разметки</html>",
            "https://jobs.example.com/vacancy/3": page_with({**POSTING, "title": "Третья"}),
        }
        calls = []

        def fetch(url):
            calls.append(url)
            return pages[url], url
        seen = {"site-jobs.example.com:" + common.url_hash("https://jobs.example.com/vacancy/3"): {}}
        items, info = jsonld.collect([self.base], "/vacancy/", 10, log=lambda s: None, seen=seen, fetch=fetch, pause=0)
        self.assertEqual(info["mode"], "links")
        self.assertEqual(info["links"], 3)
        self.assertNotIn("https://jobs.example.com/vacancy/3", calls)  # уже виденную не открываем
        [item] = items
        self.assertEqual(item["url"], "https://jobs.example.com/vacancy/1")
        self.assertEqual(item["id"], common.url_hash("https://jobs.example.com/vacancy/1"))
        # лимит страниц вакансий
        calls.clear()
        jsonld.collect([self.base], "/vacancy/", 1, log=lambda s: None, fetch=fetch, pause=0)
        self.assertEqual(len(calls), 2)


RSS = b"""<?xml version="1.0" encoding="windows-1251"?>
<!DOCTYPE rss PUBLIC "-//Netscape Communications//DTD RSS 0.91//EN" "http://my.netscape.com/publish/formats/rss-0.91.dtd">
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
<title>Jobs</title>
<item><title>Python-\xf0\xe0\xe7\xf0\xe0\xe1\xee\xf2\xf7\xe8\xea</title><link>https://jobs.example.com/v/1</link><guid>job-1</guid>
<pubDate>Mon, 14 Dec 2026 10:00:00 +0300</pubDate><description>&lt;p&gt;Django, PostgreSQL&lt;/p&gt;</description><dc:creator>Example</dc:creator></item>
<item><title>Bad link</title><link>javascript:alert(1)</link></item>
<item><title>Relative</title><link>/v/2</link><guid isPermaLink="true">https://jobs.example.com/v/2?a=1</guid><content:encoded><![CDATA[<b>Full</b> text]]></content:encoded></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Jobs</title>
<entry><title type="html">Backend &amp;amp; API</title><link rel="self" href="https://jobs.example.com/self/1"/>
<link rel="alternate" href="https://jobs.example.com/a/1"/><id>tag:jobs.example.com,2026:1</id>
<updated>2026-12-14T09:00:00Z</updated><summary>Short</summary><content type="html">&lt;p&gt;Long &lt;b&gt;text&lt;/b&gt;&lt;/p&gt;</content>
<author><name>Example Ltd</name></author></entry>
<entry><title>No link</title><id>x</id></entry>
</feed>"""


class TestRss(unittest.TestCase):
    def test_rss2(self):
        items = rss.parse_feed(RSS, "https://jobs.example.com/feed", "rss-jobs.example.com")
        self.assertEqual([i["title"] for i in items], ["Python-разработчик", "Relative"])
        first, second = items
        self.assertEqual(first["id"], "job-1")
        self.assertEqual(first["url"], "https://jobs.example.com/v/1")
        self.assertTrue(first["published"].startswith("2026-12-14T10:00:00"))
        self.assertEqual(first["text"], "Django, PostgreSQL")
        self.assertEqual(first["company"], "Example")
        self.assertEqual(second["url"], "https://jobs.example.com/v/2")
        self.assertRegex(second["id"], r"^[0-9a-f]{12}$")  # guid с ? и = не годится в имя файла: хеш
        self.assertEqual(second["text"], "Full text")

    def test_atom(self):
        [item] = rss.parse_feed(ATOM, "https://jobs.example.com/atom", "rss-x")
        self.assertEqual(item["title"], "Backend & API")
        self.assertEqual(item["url"], "https://jobs.example.com/a/1")
        self.assertRegex(item["id"], r"^[0-9a-f]{12}$")
        self.assertTrue(item["published"].startswith("2026-12-14T09:00:00"))
        self.assertEqual(item["text"], "Long text")
        self.assertEqual(item["company"], "Example Ltd")

    def test_broken(self):
        for bad in (b"<rss><channel><item><title>x</item></channel>", b"not xml at all", b""):
            with self.assertRaises(ValueError):
                rss.parse_feed(bad, "https://x.example.com/", "rss-x")
        bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><rss><channel><item><title>&b;</title></item></channel></rss>'
        with self.assertRaises(ValueError):
            rss.parse_feed(bomb, "https://x.example.com/", "rss-x")
        external = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&e;</title></item></channel></rss>'
        with self.assertRaises(ValueError):
            rss.parse_feed(external, "https://x.example.com/", "rss-x")

    def test_dates_and_fresh(self):
        self.assertEqual(rss.parse_date("garbage"), "")
        self.assertEqual(rss.parse_date("2026-12-01"), "2026-12-01T00:00:00")
        items = [{"published": "2000-01-01T00:00:00+00:00"}, {"published": ""}, {"published": "2999-01-01T00:00:00"}]
        self.assertEqual(len(rss.fresh(items, 3)), 2)


class TestHirehiSalary(unittest.TestCase):
    def detail(self, **extra):
        page = f'<script type="application/ld+json">{json.dumps({**POSTING, **extra})}</script>'
        item = {"url": "https://hirehi.ru/x-1", "salary": "не указана"}
        with mock.patch.object(hirehi, "get", lambda url: page):
            hirehi.detail_hirehi(item)
        return item["salary"]

    def test_salary_is_text(self):
        # раньше в ленту попадал сырой JSON: {"@type": "MonetaryAmount", ...}
        base = {"@type": "MonetaryAmount", "currency": "RUB", "value": {"@type": "QuantitativeValue", "value": 57500, "unitText": "MONTH"}}
        self.assertEqual(self.detail(baseSalary=base), "57 500 ₽ в месяц".replace(" ", " "))
        self.assertEqual(self.detail(baseSalary=None), "не указана")


class TestTelegramPages(unittest.TestCase):
    @staticmethod
    def page(first, last, start):
        import datetime as dt
        posts = []
        for n in range(first, last + 1):
            when = (start - dt.timedelta(days=last - n)).isoformat()
            posts.append(f'<div data-post="chan_x/{n}"><div class="tgme_widget_message_text">Python {n}</div>'
                         f'<time datetime="{when}"></time></div>')
        return "".join(posts)

    def test_pages_go_back_until_old(self):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        pages = {"https://t.me/s/chan_x": self.page(21, 30, now),
                 "https://t.me/s/chan_x?before=21": self.page(11, 20, now - dt.timedelta(days=10)),
                 "https://t.me/s/chan_x?before=11": self.page(1, 10, now - dt.timedelta(days=20))}
        calls = []
        def fake_get(url):
            calls.append(url)
            return pages[url]
        with mock.patch.object(telegram, "get", fake_get), mock.patch.object(telegram, "PAUSE", 0):
            items = telegram.fetch_telegram({"channels": ["chan_x"], "days": 14, "pages": 5}, lambda m: None)
        self.assertEqual(calls, ["https://t.me/s/chan_x", "https://t.me/s/chan_x?before=21"])
        self.assertEqual(sorted(int(i["id"]) for i in items), list(range(17, 31)))

    def test_stops_on_seen_page(self):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        hour = dt.timedelta(hours=1)
        pages = {"https://t.me/s/chan_x": self.page(21, 22, now), "https://t.me/s/chan_x?before=21": self.page(19, 20, now - hour),
                 "https://t.me/s/chan_x?before=19": self.page(17, 18, now - 2 * hour)}
        calls = []
        def fake_get(url):
            calls.append(url)
            return pages[url]
        # 19 и 20 забрал прошлый прогон: эту страницу ещё читаем, а дальше не листаем
        seen = {"tg-chan_x:19": {}, "tg-chan_x:20": {}, "tg-other:17": {}}
        with mock.patch.object(telegram, "get", fake_get), mock.patch.object(telegram, "PAUSE", 0):
            telegram.fetch_telegram({"channels": ["chan_x"], "days": 14, "pages": 3, "_seen": seen}, lambda m: None)
        self.assertEqual(calls, ["https://t.me/s/chan_x", "https://t.me/s/chan_x?before=21"])

    def test_one_page_by_default(self):
        import datetime as dt
        now = dt.datetime.now(dt.timezone.utc)
        calls = []
        def fake_get(url):
            calls.append(url)
            return self.page(21, 30, now)
        with mock.patch.object(telegram, "get", fake_get), mock.patch.object(telegram, "PAUSE", 0):
            telegram.fetch_telegram({"channels": ["chan_x"], "days": 30}, lambda m: None)
        self.assertEqual(calls, ["https://t.me/s/chan_x"])


class TestFilterWords(unittest.TestCase):
    def test_round_trip(self):
        rx = r"python|django|\bqa\b|sre\b|data scien|1с|1c|c\+\+|node\.js|back-end"
        words = srcedit.regex_words(rx)
        self.assertEqual([w["t"] for w in words], ["python", "django", "qa", "sre", "data scien", "1с", "1c", "c++", "node.js", "back-end"])
        self.assertEqual(words[2], {"t": "qa", "s": True, "e": True})
        self.assertEqual(words[3], {"t": "sre", "s": False, "e": True})
        self.assertEqual(srcedit.words_regex(words), rx)

    def test_not_words(self):
        for rx in (".", "python|go(lang)?", r"a\dz", "mini ?app", "a||b", "[ab]c", r"x\b|y\bz", "trailing\\"):
            self.assertIsNone(srcedit.regex_words(rx), rx)
        self.assertEqual(srcedit.regex_words("(?!)"), [])
        self.assertEqual(srcedit.regex_words(""), [])

    def test_words_escape(self):
        rx = srcedit.words_regex(["c++", {"t": "qa", "s": True, "e": True}, "  1с  ", "c#", "a.b", "c++"], "(?!)")
        self.assertEqual(rx, r"c\+\+|\bqa\b|1с|c\#|a\.b")
        import re
        self.assertTrue(re.search(rx, "Senior C++ dev", re.I))
        self.assertFalse(re.search(rx, "aqab", re.I))
        self.assertEqual(srcedit.words_regex([], "(?!)"), "(?!)")
        with self.assertRaises(srcedit.Invalid):
            srcedit.words_regex(["x" * 81])


class TestValidation(unittest.TestCase):
    def test_unknown_and_grandfathered_keys(self):
        with self.assertRaisesRegex(srcedit.Invalid, "неизвестное поле"):
            srcedit.validate_section("telegram", {"channels": ["job_python"], "evil": 1}, {"channels": []})
        old = {"channels": ["job_python"], "legacy": {"x": 1}}
        out = srcedit.validate_section("telegram", {"channels": ["job_python"], "legacy": {"x": 1}}, old)
        self.assertEqual(out["legacy"], {"x": 1})
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("telegram", {"channels": [], "legacy": {"x": 2}}, old)

    def test_links(self):
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x.ru/", "https://a b.ru/", "//x.ru/a", "x" * 600):
            with self.assertRaises(srcedit.Invalid, msg=bad):
                srcedit.validate_section("hirehi", {"urls": [bad]}, {})
        out = srcedit.validate_section("hirehi", {"urls": [" https://hirehi.ru/x ", "https://hirehi.ru/x"], "pages": 1}, {})
        self.assertEqual(out["urls"], ["https://hirehi.ru/x"])
        # свои сайты: ещё и без hh.ru, kwork.ru, локальных адресов и чужих портов
        for bad in ("https://hh.ru/search", "https://spb.hh.ru/x", "https://kwork.ru/projects", "http://127.0.0.1/",
                    "http://10.0.0.1/jobs", "https://example.com:8443/jobs", "http://localhost/x"):
            with self.assertRaises(srcedit.Invalid, msg=bad):
                srcedit.validate_section("site_x", {"use": "jsonld", "pages": [bad]}, None)
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("site_x", {"use": "jsonld", "pages": []}, None)
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("rss_x", {"use": "rss", "feeds": ["https://example.com/rss"], "pages": ["x"]}, None)

    def test_channels(self):
        out = srcedit.validate_section("telegram", {"channels": ["job_python", "@pythonrabota", "https://t.me/s/young_june", "t.me/program_job"]}, {})
        self.assertEqual(out["channels"], ["job_python", "pythonrabota", "young_june", "program_job"])
        for bad in ("abc", "bad name", "x" * 33, "https://evil.com/job_python", "t.me/joinchat/xyz/1", 5):
            with self.assertRaises(srcedit.Invalid, msg=str(bad)):
                srcedit.validate_section("telegram", {"channels": [bad]}, {})

    def test_types_and_regex(self):
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("hh", {"queries": [{"text": "python"}], "days": "3"}, {})
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("hh", {"queries": [{"text": ["a", "b"]}]}, {})  # у hh списков нет
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("hh", {"queries": [{"bad key!": "x"}]}, {})
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("telegram_freelance", {"use": "telegram", "filter_include": "(oops"}, {"use": "telegram"})
        with self.assertRaisesRegex(srcedit.Invalid, "use"):
            srcedit.validate_section("telegram_freelance", {"use": "rss", "feeds": ["https://x.com/r"]}, {"use": "telegram"})
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("Bad-Key", {}, {})
        out = srcedit.validate_section("telegram_freelance", {"use": "telegram", "channels": ["freelance_feed"],
                                                              "filter_include": {"words": ["python", "бот"]},
                                                              "filter_exclude": {"words": []}}, {"use": "telegram"})
        self.assertEqual(out["filter_include"], "python|бот")
        self.assertEqual(out["filter_exclude"], "(?!)")
        out = srcedit.validate_section("kwork", {"queries": [{"c": "41", "prices-filters[]": ["3", "4"]}], "pause": 4}, {})
        self.assertEqual(out["queries"][0]["prices-filters[]"], ["3", "4"])

    def test_unknown_use_generic(self):
        out = srcedit.validate_section("custom", {"use": "custom", "x": [1, "https://ok.example.com"]}, None) \
            if "custom" in srcedit.SOURCES else srcedit.generic_json({"x": [1, "https://ok.example.com"]}, "custom")
        self.assertEqual(out["x"][1], "https://ok.example.com")
        with self.assertRaises(srcedit.Invalid):
            srcedit.generic_json({"x": "javascript://alert(1)"}, "custom")

    def test_channel_name(self):
        self.assertEqual(srcedit.channel_name("@job_python"), "job_python")
        self.assertEqual(srcedit.channel_name("https://t.me/job_python?x=1"), "job_python")
        self.assertEqual(srcedit.channel_name("https://t.me/../../etc"), "")


class TestSSRF(unittest.TestCase):
    def test_bad_addresses(self):
        for url in ("http://127.0.0.1/", "http://10.1.2.3/", "http://169.254.169.254/latest/meta-data/", "http://[::1]/",
                    "http://localhost/", "http://foo.localhost/", "http://192.168.0.1/", "http://0.0.0.0/", "http://224.0.0.1/",
                    "http://[::ffff:10.0.0.1]/", "https://example.com:8080/", "ftp://example.com/", "file:///etc/passwd",
                    "https://user:pw@example.com/", "javascript:alert(1)", "http://100.64.0.1/"):
            with self.assertRaises(common.UnsafeURL, msg=url):
                common.check_public_url(url)
        self.assertEqual(common.check_public_url("https://example.com/jobs")[1:], ("example.com", 443))
        self.assertEqual(common.check_public_url("http://example.com:80/x")[2], 80)

    def test_blocked_sites(self):
        for url in ("https://hh.ru/search/vacancy", "https://spb.hh.ru/vacancy/1", "https://api.hh.ru/", "https://headhunter.ru/",
                    "https://kwork.ru/projects", "https://www.kwork.ru/"):
            with self.assertRaises(common.UnsafeURL, msg=url) as ctx:
                common.check_public_url(url)
            self.assertRegex(str(ctx.exception), "hh.ru|kwork.ru")
        common.check_public_url("https://notkwork.ru/")
        common.check_public_url("https://hhh.ru/")

    def test_dns_to_private(self):
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with mock.patch("socket.getaddrinfo", return_value=fake):
            with self.assertRaises(common.UnsafeURL):
                common.resolve_public("rebind.example.com", 443)
        with mock.patch("socket.getaddrinfo", return_value=fake[:1]):
            self.assertEqual(common.resolve_public("ok.example.com", 443), [(socket.AF_INET, "93.184.216.34")])
        with mock.patch("socket.getaddrinfo", side_effect=socket.gaierror("nope")):
            with self.assertRaisesRegex(common.UnsafeURL, "DNS"):
                common.resolve_public("nope.example.com", 443)

    def test_ip_public(self):
        self.assertTrue(common.ip_public("8.8.8.8"))
        self.assertTrue(common.ip_public("2001:4860:4860::8888"))
        for ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "::1", "fe80::1", "fc00::1",
                   "::ffff:127.0.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.251", "ff02::1", "not-an-ip"):
            self.assertFalse(common.ip_public(ip), ip)


# ---------- поддельный сайт ----------

class Site:
    routes = {}
    hits = []  # пути запросов: сколько раз сборщик открывал страницу


class SiteHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        Site.hits.append(self.path)
        status, headers, body = Site.routes.get(self.path, (404, {}, b"not found"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        body = body.encode("utf-8") if isinstance(body, str) else body
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MockSiteCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), SiteHandler)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        cls.other_port = other.getsockname()[1]
        other.close()
        b = cls.base
        Site.routes = {
            "/list": (200, {"Content-Type": "text/html"}, page_with({**POSTING, "url": b + "/vacancy/101"},
                                                                   {**POSTING, "title": "Senior QA", "identifier": "102", "url": b + "/vacancy/102"})),
            "/links": (200, {}, '<a href="/vacancy/1">Один</a><a href="/vacancy/2">Два</a>'),
            "/vacancy/1": (200, {}, page_with({**POSTING, "title": "Python backend"})),
            "/vacancy/2": (200, {}, page_with({**POSTING, "title": "Django developer", "identifier": "2"})),
            "/plain": (200, {}, "<html><body>Просто страница без разметки</body></html>"),
            "/feed": (200, {"Content-Type": "application/rss+xml"}, RSS),
            "/redir-private": (302, {"Location": "http://10.0.0.1/secret"}, b""),
            "/redir-loopback": (302, {"Location": f"http://127.0.0.1:{cls.other_port}/x"}, b""),
            "/redir-meta": (301, {"Location": "http://169.254.169.254/latest/meta-data/"}, b""),
            "/redir-ftp": (302, {"Location": "ftp://example.com/x"}, b""),
            "/redir-hh": (302, {"Location": "https://hh.ru/vacancy/1"}, b""),
            "/redir-ok": (302, {"Location": "/list"}, b""),
            "/big": (200, {}, b"x" * (common.MAX_BYTES + 10)),
        }
        cls.env = mock.patch.dict(os.environ, {common.TEST_ALLOW_ENV: f"127.0.0.1:{cls.port}"})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.server.shutdown()
        cls.server.server_close()


class TestMockSite(MockSiteCase):
    def test_hook_only_with_env(self):
        data, final = common.public_fetch(self.base + "/plain")
        self.assertIn("без разметки", data.decode())
        with mock.patch.dict(os.environ, {common.TEST_ALLOW_ENV: ""}):
            with self.assertRaises(common.UnsafeURL):
                common.public_fetch(self.base + "/plain")
        # хук пускает только loopback и только свой порт
        with mock.patch.dict(os.environ, {common.TEST_ALLOW_ENV: "10.0.0.1:80"}):
            with self.assertRaises(common.UnsafeURL):
                common.check_public_url("http://10.0.0.1/")

    def test_redirects_checked(self):
        for path in ("/redir-private", "/redir-loopback", "/redir-meta", "/redir-ftp", "/redir-hh"):
            with self.assertRaises(common.UnsafeURL, msg=path):
                common.public_fetch(self.base + path)
        data, final = common.public_fetch(self.base + "/redir-ok")
        self.assertEqual(final, self.base + "/list")

    def test_size_limit(self):
        with self.assertRaisesRegex(ValueError, "5 МБ"):
            common.public_fetch(self.base + "/big")

    def test_check_site_list(self):
        res = srcedit.check_site(self.base + "/list", "", "python|django", r"\bqa\b", pause=0)
        self.assertTrue(res["ok"])
        self.assertEqual((res["found"], res["passed"], res["mode"]), (2, 1, "list"))
        self.assertEqual(res["examples"][0]["company"], "Пример Софт")
        self.assertEqual(res["examples"][0]["salary"], "от 150 000 до 250 000 ₽ в месяц")
        self.assertTrue(res["examples"][0]["pass"])
        self.assertFalse(res["examples"][1]["pass"])

    def test_check_site_links_and_none(self):
        res = srcedit.check_site(self.base + "/links", "/vacancy/", "python|django", "(?!)", pause=0)
        self.assertEqual((res["ok"], res["found"], res["mode"], res["links"], res["details"]), (True, 2, "links", 2, 2))
        res = srcedit.check_site(self.base + "/plain", "", "python", "(?!)", pause=0)
        self.assertFalse(res["ok"])
        self.assertIn("нет разметки schema.org JobPosting", res["note"])
        self.assertIn("Claude Code", res["note"])

    def test_check_rss(self):
        res = srcedit.check_rss(self.base + "/feed", 100000, "python", "(?!)")
        self.assertEqual((res["ok"], res["found"], res["passed"]), (True, 2, 1))
        res = srcedit.check_rss(self.base + "/plain", 3, "", "(?!)")
        self.assertFalse(res["ok"])

    def test_collectors_refuse_private(self):
        logs = []
        self.assertEqual(rss.fetch_rss({"feeds": ["http://10.0.0.1/feed"], "days": 3}, logs.append), [])
        self.assertTrue(any("частной сети" in x for x in logs))
        logs.clear()
        self.assertEqual(jsonld.fetch_jsonld({"pages": [f"http://127.0.0.1:{self.other_port}/"]}, logs.append), [])
        self.assertTrue(logs)
        items = jsonld.fetch_jsonld({"pages": [self.base + "/list"]}, lambda s: None)
        self.assertEqual(len(items), 2)


class TestWebSources(MockSiteCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="prichal-test-"))
        web.set_root(self.tmp)
        web._BACKED.clear()
        web.CHECK["last"] = 0.0
        web.CHECKED_OK.clear()

    def tearDown(self):
        web.set_root(web.CODE_ROOT)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, **payload):
        web.CHECK["last"] = 0.0
        return web.check_source(payload)

    def test_check_refuses(self):
        for url, why in (("https://hh.ru/search/vacancy?text=python", "hh.ru"), ("https://spb.hh.ru/", "hh.ru"),
                         ("https://kwork.ru/projects", "kwork"), ("http://169.254.169.254/", "частной"),
                         ("http://127.0.0.1:1/", "порты"), ("javascript:alert(1)", "http")):
            with self.assertRaisesRegex(ValueError, why, msg=url):
                self.check(kind="site", url=url)
        with self.assertRaises(ValueError):
            self.check(kind="ftp", url="x")
        with self.assertRaises(ValueError):
            self.check(kind="telegram", channel="../etc")

    def test_rate_limit_and_lock(self):
        web.check_source({"kind": "site", "url": self.base + "/list"})
        with self.assertRaisesRegex(ValueError, "2 секунды"):
            web.check_source({"kind": "site", "url": self.base + "/list"})
        web.CHECK["lock"].acquire()
        try:
            web.CHECK["last"] = 0.0
            with self.assertRaisesRegex(ValueError, "другая проверка"):
                web.check_source({"kind": "site", "url": self.base + "/list"})
        finally:
            web.CHECK["lock"].release()

    def test_save_flow(self):
        cfg_path = self.tmp / "config.json"
        # нового сайта без проверки нет
        with self.assertRaisesRegex(ValueError, "Проверить"):
            web.save_sources({"section": {"use": "jsonld", "pages": [self.base + "/list"]}})
        self.assertFalse(cfg_path.exists())
        self.assertTrue(self.check(kind="site", url=self.base + "/list")["ok"])
        r = web.save_sources({"section": {"use": "jsonld", "pages": [self.base + "/list"], "title": "Тест", "max_details": 5}})
        self.assertTrue(r["created"])
        self.assertEqual(r["key"], "site_127_0_0_1")
        cfg = json.loads(cfg_path.read_text())
        self.assertEqual(cfg["site_127_0_0_1"]["pages"], [self.base + "/list"])
        self.assertIn("telegram", cfg)  # создан из config.example.json
        # правка: копия .bak один раз за сеанс
        web.save_sources({"key": "telegram", "section": {**cfg["telegram"], "channels": ["job_python"]}})
        web.save_sources({"filters": {"include": {"words": ["python", "django"]}, "exclude": {"words": [{"t": "qa", "s": True, "e": True}]}}})
        cfg = json.loads(cfg_path.read_text())
        self.assertEqual(cfg["include"], "python|django")
        self.assertEqual(cfg["exclude"], r"\bqa\b")
        self.assertEqual(len(list(self.tmp.glob("config.json.bak-*"))), 1)
        for bad in ({"key": "telegram", "section": {"channels": ["bad name"]}},
                    {"key": "nope", "section": {}},
                    {"filters": {"evil": 1}},
                    {"filters": {"include": "(broken"}},
                    {"delete": "telegram"},
                    {"key": "telegram", "section": {"use": "rss", "feeds": ["https://x.com/r"]}}):
            with self.assertRaises(ValueError, msg=str(bad)):
                web.save_sources(bad)
        web.save_sources({"delete": "site_127_0_0_1"})
        self.assertNotIn("site_127_0_0_1", json.loads(cfg_path.read_text()))
        # сломанный config.json не затираем
        cfg_path.write_text("{oops", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "не читается"):
            web.save_sources({"filters": {"days": 3}})
        self.assertEqual(cfg_path.read_text(), "{oops")

    def test_fetch_guard(self):
        with self.assertRaisesRegex(ValueError, "Подтвердите"):
            web.start_fetch({"key": "kwork"})
        with self.assertRaisesRegex(ValueError, "Подтвердите"):
            web.start_fetch({"key": "hh"})
        with self.assertRaises(ValueError):
            web.start_fetch({"key": "../x"})

    def test_filter_test_local(self):
        day = self.tmp / "inbox" / "2026-12-14"
        day.mkdir(parents=True)
        (day / "index.json").write_text(json.dumps([
            {"source": "hh", "id": "1", "title": "Python-разработчик", "file": "inbox/2026-12-14/hh-1.md", "section": "hh"},
            {"source": "hh", "id": "2", "title": "QA Python", "file": "inbox/2026-12-14/hh-2.md", "section": "hh"},
            {"source": "tg-job_python", "id": "3", "title": "#middle", "file": "inbox/2026-12-14/tg-job_python-3.md", "section": "telegram"},
        ]), encoding="utf-8")
        (day / "tg-job_python-3.md").write_text("# #middle\n\n## Текст вакансии\n\nИщем Django разработчика", encoding="utf-8")
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "seen.json").write_text(json.dumps({"hh:9": {"date": "2026-12-14", "status": "filtered", "title": "Go developer"}}))
        r = web.test_filter({"include": {"words": ["python", "django", "go"]}, "exclude": {"words": [{"t": "qa", "s": True, "e": True}]}})
        self.assertEqual((r["total"], r["passed"], r["filtered"], r["filtered_back"]), (3, 2, 1, 1))
        self.assertEqual(r["dates"], ["2026-12-14"])



# ---------- исправления после ревью: рекурсия, дубли, заглушки, общий identifier, кодировка, --section ----------

def fake_fetch(pages, calls=None):
    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url not in pages:
            raise OSError("404")
        return pages[url], url
    return fetch


class TestJsonLdHardening(unittest.TestCase):
    base = "https://jobs.example.com/search?q=python"

    def collect(self, pages, start=None, max_details=10, seen=None, calls=None, pattern="/vacancy/"):
        return jsonld.collect(start or [self.base], pattern, max_details, log=lambda s: None, seen=seen,
                              fetch=fake_fetch(pages, calls), pause=0)

    def test_text_nested_lists_fast(self):
        import time as _time
        deep = "Python"
        for _ in range(40):
            deep = [deep, deep]
        started = _time.monotonic()
        out = jsonld._text(deep)
        self.assertLess(_time.monotonic() - started, 1.0)
        self.assertIsInstance(out, str)
        # ширина: из длинного списка берём первые TEXT_WIDTH
        wide = jsonld._text([str(i) for i in range(10000)], 100000)
        self.assertEqual(len(wide.split(", ")), jsonld.TEXT_WIDTH)
        self.assertEqual(jsonld._text(["Python", ["Django", {"name": "Celery"}]]), "Python, Django, Celery")
        # и в вакансии целиком: skills из 40 уровней [[...]] (старый код считал каждый уровень дважды, 2^40)
        nested = "Python"
        for _ in range(40):
            nested = [nested]
        started = _time.monotonic()
        [item] = jsonld.page_postings(page_with({**POSTING, "skills": nested, "hiringOrganization": nested}), self.base, "s")[0]
        self.assertLess(_time.monotonic() - started, 1.0)
        self.assertEqual(item["id"], "101")

    def test_recursion_json_skipped(self):
        page = page_with("[" * 100000, POSTING)
        self.assertEqual(len(jsonld.ld_scripts(page)), 1)
        self.assertEqual(len(common.ld_blocks(page)), 1)
        items, info = self.collect({self.base: page_with("[" * 100000)})
        self.assertEqual((items, info["pages"]), ([], 1))

    def test_dedup_across_pages(self):
        second = self.base + "&page=2"
        pages = {self.base: page_with(POSTING), second: page_with(POSTING, {**POSTING, "title": "Вторая", "url": "/vacancy/102",
                                                                            "identifier": "102"})}
        items, _ = self.collect(pages, start=[self.base, second])
        self.assertEqual([i["id"] for i in items], ["101", "102"])
        # режим ссылок: одна ссылка с двух страниц открывается один раз
        calls = []
        pages = {self.base: '<a href="/vacancy/1">a</a>', second: '<a href="/vacancy/1">a</a><a href="/vacancy/2">b</a>',
                 "https://jobs.example.com/vacancy/1": page_with({**POSTING, "url": None}),
                 "https://jobs.example.com/vacancy/2": page_with({**POSTING, "url": None, "title": "Два"})}
        items, _ = self.collect(pages, start=[self.base, second], calls=calls)
        self.assertEqual(calls.count("https://jobs.example.com/vacancy/1"), 1)
        self.assertEqual(len(items), 2)
        self.assertEqual(len({i["id"] for i in items}), 2)

    def test_no_jobposting_remembered(self):
        cat = "https://jobs.example.com/vacancy/category-python"
        pages = {self.base: '<a href="/vacancy/1">a</a><a href="/vacancy/category-python">кат</a>',
                 "https://jobs.example.com/vacancy/1": page_with({**POSTING, "url": None}),
                 cat: "<html>список без разметки</html>"}
        items, info = self.collect(pages)
        self.assertEqual(len(items), 1)
        key = "site-jobs.example.com:" + common.url_hash(cat)
        self.assertEqual(info["no_jobposting"], [(key, cat)])
        # страница, которая не открылась, не запоминается: в следующий раз попробуем снова
        del pages[cat]
        _, info = self.collect(pages)
        self.assertEqual(info["no_jobposting"], [])
        # запомненная в seen больше не открывается
        calls = []
        pages[cat] = "<html>список без разметки</html>"
        self.collect(pages, seen={key: {"status": "no_jobposting"}}, calls=calls)
        self.assertNotIn(cat, calls)
        # fetch_jsonld отдаёт их в список, который положил fetch.py
        cfg = {"pages": [self.base], "_no_jobposting": []}
        with mock.patch.object(jsonld, "collect", return_value=([], {"no_jobposting": [(key, cat)]})):
            jsonld.fetch_jsonld(cfg, lambda s: None)
        self.assertEqual(cfg["_no_jobposting"], [(key, cat)])

    def test_itemlist_stubs_open_details(self):
        stub = lambda n: {"@type": "ListItem", "position": n, "item": {"@type": "JobPosting", "title": f"Заглушка {n}",  # noqa: E731
                                                                         "url": f"/vacancy/{n}"}}
        listing = {"@type": "ItemList", "itemListElement": [stub(1), stub(2), stub(3)]}
        full = {**POSTING, "url": "https://jobs.example.com/vacancy/1", "identifier": "other"}
        calls = []
        pages = {self.base: page_with(listing),
                 "https://jobs.example.com/vacancy/1": page_with(full),
                 "https://jobs.example.com/vacancy/2": "<html>без разметки</html>",
                 "https://jobs.example.com/vacancy/3": page_with(full)}
        items, info = self.collect(pages, max_details=2, calls=calls)
        self.assertEqual(info["mode"], "list")
        self.assertEqual(len(items), 2)
        first, second = items
        self.assertEqual(first["id"], common.url_hash("https://jobs.example.com/vacancy/1"))
        self.assertIn("бэкенд на Django", first["text"])
        self.assertEqual(first["company"], "Пример Софт")
        self.assertEqual(first["url"], "https://jobs.example.com/vacancy/1")
        # без разметки на странице деталей остаётся заглушка
        self.assertEqual((second["title"], second["text"]), ("Заглушка 2", ""))
        # третью не открыли (лимит max_details) и не взяли: придёт в следующий прогон, а не заглушкой
        self.assertNotIn("https://jobs.example.com/vacancy/3", calls)
        self.assertEqual(info["deferred"], 1)
        # виденную заглушку не открываем
        calls.clear()
        seen = {f"site-jobs.example.com:{first['id']}": {}}
        self.collect(pages, max_details=1, seen=seen, calls=calls)
        self.assertNotIn("https://jobs.example.com/vacancy/1", calls)
        self.assertIn("https://jobs.example.com/vacancy/2", calls)

    def test_shared_identifier(self):
        company = {"@type": "PropertyValue", "value": "company-7"}
        a = {**POSTING, "identifier": company, "url": "/vacancy/1"}
        b = {**POSTING, "identifier": company, "url": "/vacancy/2", "title": "Другая"}
        items = jsonld.page_postings(page_with(a, b), self.base, "s")[0]
        self.assertEqual([i["id"] for i in items], [common.url_hash("https://jobs.example.com/vacancy/1"),
                                                    common.url_hash("https://jobs.example.com/vacancy/2")])
        # и когда на странице одна: id компании не станет id вакансии, будущие не считаются виденными
        [one] = jsonld.page_postings(page_with(a), self.base, "s")[0]
        self.assertNotEqual(one["id"], "company-7")
        # повтор id на странице при разных адресах (identifier из параметра совпал, пути разные): хеш адреса
        c = {**POSTING, "identifier": "7", "url": "/a?id=7"}
        d = {**POSTING, "identifier": "7", "url": "/b?id=7"}
        ids = [i["id"] for i in jsonld.page_postings(page_with(c, d), self.base, "s")[0]]
        self.assertEqual(len(set(ids)), 2)
        # identifier в конце разных путей (номер внутри компании на агрегаторе): разные вакансии
        g = {**POSTING, "identifier": "7", "url": "/a/7"}
        h = {**POSTING, "identifier": "7", "url": "/b/7", "title": "Другая"}
        items = jsonld.page_postings(page_with(g, h), self.base, "s")[0]
        self.assertEqual([i["id"] for i in items], [jsonld.vacancy_hash("https://jobs.example.com/a/7"),
                                                    jsonld.vacancy_hash("https://jobs.example.com/b/7")])
        self.assertEqual(jsonld._same_vacancy(*[{"id": "7", "url": f"https://jobs.example.com/{x}/7"} for x in "ab"], "7", "7"), False)
        # повтор id за прогон на разных страницах
        second = self.base + "&page=2"
        items, _ = self.collect({self.base: page_with(c), second: page_with(d)}, start=[self.base, second])
        self.assertEqual(len({i["id"] for i in items}), 2)
        # без своей ссылки общий identifier не склеивает разные вакансии
        e = {**POSTING, "url": None, "identifier": "company-7"}
        f = {**POSTING, "url": None, "identifier": "company-7", "title": "Другая"}
        self.assertEqual(len(jsonld.page_postings(page_with(e, f), self.base, "s", fallback_url=self.base)[0]), 2)


class TestJsonLdStubsAndIds(unittest.TestCase):
    """Второй круг: якоря на той же странице, выбор вакансии со страницы деталей, отложенные заглушки,
    один id у одной вакансии в разных ссылках, identifier только из номера вакансии, хеш без отслеживания"""
    base = "https://jobs.example.com/search?q=python"

    def collect(self, pages, start=None, max_details=10, seen=None, calls=None):
        return jsonld.collect(start or [self.base], "/vacancy/", max_details, log=lambda s: None, seen=seen,
                              fetch=fake_fetch(pages, calls), pause=0)

    def test_anchor_stubs_on_same_page(self):
        page_url = "https://jobs.example.com/jobs"
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "position": n, "item": {"@type": "JobPosting", "title": f"Вакансия {n}", "url": f"/jobs#job-{n}"}}
            for n in (1, 2, 3)]}
        calls = []
        items, info = self.collect({page_url: page_with(listing)}, start=[page_url], calls=calls)
        self.assertEqual([i["title"] for i in items], ["Вакансия 1", "Вакансия 2", "Вакансия 3"])
        self.assertEqual(len({i["id"] for i in items}), 3)
        self.assertEqual(calls, [page_url])  # страница открыта один раз, детали не открывались
        self.assertEqual((info["details"], info["deferred"]), (0, 0))
        # id стабильны между прогонами
        again, _ = self.collect({page_url: page_with(listing)}, start=[page_url])
        self.assertEqual([i["id"] for i in again], [i["id"] for i in items])

    def test_detail_page_picks_matching_posting(self):
        stub = lambda n, **kw: {"@type": "ListItem", "position": n, "item": {  # noqa: E731
            "@type": "JobPosting", "title": f"Заглушка {n}", "url": f"/vacancy/{n}", **kw}}
        listing = {"@type": "ItemList", "itemListElement": [stub(2), stub(3, identifier="x3"), stub(4)]}
        similar = {**POSTING, "title": "Похожая", "url": "/vacancy/5", "identifier": "5"}
        pages = {self.base: page_with(listing),
                 # на странице деталей сначала «похожие вакансии», нужная вторая
                 "https://jobs.example.com/vacancy/2": page_with(similar, {**POSTING, "title": "Вторая", "url": "/vacancy/2"}),
                 "https://jobs.example.com/vacancy/3": page_with(similar, {**POSTING, "title": "Третья", "url": None,
                                                                            "identifier": "x3"}),
                 "https://jobs.example.com/vacancy/4": page_with(similar, {**similar, "url": "/vacancy/6", "identifier": "6"})}
        items, info = self.collect(pages)
        self.assertEqual([i["title"] for i in items], ["Вторая", "Третья", "Заглушка 4"])
        self.assertEqual([i["url"] for i in items], [f"https://jobs.example.com/vacancy/{n}" for n in (2, 3, 4)])
        self.assertIn("бэкенд на Django", items[0]["text"])
        self.assertEqual(items[2]["text"], "")  # подходящей вакансии на странице нет: остаётся заглушка
        self.assertEqual(info["details"], 3)
        # ровно одна вакансия на странице: она, даже с другим адресом
        pages["https://jobs.example.com/vacancy/4"] = page_with(similar)
        items, _ = self.collect(pages)
        self.assertEqual((items[2]["title"], items[2]["url"]), ("Похожая", "https://jobs.example.com/vacancy/4"))

    def test_pick_address_before_identifier(self):
        # identifier общий: сначала на странице чужая вакансия с тем же identifier, нужная по адресу вторая
        listing = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": 1, "item": {
            "@type": "JobPosting", "title": "Заглушка", "url": "/vacancy/11", "identifier": "777"}}]}
        other = {**POSTING, "title": "Чужая", "url": "/vacancy/22", "identifier": "777", "description": "чужой текст"}
        mine = {**POSTING, "title": "Нужная", "url": "/vacancy/11", "identifier": "777", "description": "нужный текст"}
        pages = {self.base: page_with(listing), "https://jobs.example.com/vacancy/11": page_with(other, mine)}
        [item] = self.collect(pages)[0]
        self.assertEqual((item["title"], item["text"]), ("Нужная", "нужный текст"))
        # без совпадения адреса и при нескольких вакансиях: по identifier
        pages["https://jobs.example.com/vacancy/11"] = page_with({**POSTING, "title": "Похожая", "url": "/vacancy/33"},
                                                                 {**other, "title": "По номеру"})
        [item] = self.collect(pages)[0]
        self.assertEqual(item["title"], "По номеру")

    def test_pick_after_redirect(self):
        listing = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": 1, "item": {
            "@type": "JobPosting", "title": "Заглушка", "url": "/v/101"}}]}
        final = "https://jobs.example.com/vacancy/python-101"
        similar = {**POSTING, "title": "Похожая", "url": "/vacancy/5", "identifier": "5"}
        mine = {**POSTING, "title": "Нужная", "url": final, "identifier": None, "description": "полный текст"}
        detail = page_with(similar, mine)

        def fetch(url):
            if url == self.base:
                return page_with(listing), url
            if url == "https://jobs.example.com/v/101":
                return detail, final  # сайт ответил переадресацией
            raise OSError("404")
        items, info = jsonld.collect([self.base], "", 10, log=lambda s: None, fetch=fetch, pause=0)
        [item] = items
        self.assertEqual((item["title"], item["text"]), ("Нужная", "полный текст"))
        self.assertEqual(item["url"], "https://jobs.example.com/v/101")  # ссылка и id заглушки остаются
        self.assertEqual(item["id"], jsonld.vacancy_hash("https://jobs.example.com/v/101"))
        self.assertEqual(info["details"], 1)

    def test_anchor_trailing_slash(self):
        page_url = "https://jobs.example.com/jobs/"
        self.assertEqual(jsonld.canon_url(page_url), jsonld.canon_url("https://jobs.example.com/jobs#job-1"))
        listing = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "position": n, "item": {"@type": "JobPosting", "title": f"Вакансия {n}",
                                                          "url": f"https://jobs.example.com/jobs#job-{n}"}} for n in (1, 2)]}
        calls = []
        items, info = self.collect({page_url: page_with(listing)}, start=[page_url], calls=calls)
        self.assertEqual([i["title"] for i in items], ["Вакансия 1", "Вакансия 2"])
        self.assertEqual(len({i["id"] for i in items}), 2)
        self.assertEqual(calls, [page_url])
        self.assertEqual((info["details"], info["deferred"]), (0, 0))

    def test_same_fallback_url_different_ids(self):
        page_url = "https://jobs.example.com/careers"
        a = {**POSTING, "url": None, "identifier": None, "title": "Python"}
        b = {**POSTING, "url": None, "identifier": None, "title": "Go"}
        items, _ = self.collect({page_url: page_with(a, b)}, start=[page_url])
        self.assertEqual([i["title"] for i in items], ["Python", "Go"])
        self.assertEqual({i["url"] for i in items}, {page_url})
        self.assertEqual(len({i["id"] for i in items}), 2)
        # и со ссылкой на саму страницу списка
        items, _ = self.collect({page_url: page_with({**a, "url": page_url}, {**b, "url": page_url})}, start=[page_url])
        self.assertEqual(len({i["id"] for i in items}), 2)

    def test_stub_with_failed_detail_taken_as_is(self):
        stub = lambda n: {"@type": "ListItem", "position": n, "item": {"@type": "JobPosting", "title": f"З {n}",  # noqa: E731
                                                                         "url": f"/vacancy/{n}"}}
        listing = {"@type": "ItemList", "itemListElement": [stub(1), stub(2)]}
        failed = "https://jobs.example.com/vacancy/2"
        calls = []

        def fetch(url):
            calls.append(url)
            if url == self.base:
                return page_with(listing), url
            if url == "https://jobs.example.com/vacancy/1":
                return page_with({**POSTING, "url": None}), url
            raise OSError("HTTP 403")
        run = lambda seen=None: jsonld.collect([self.base], "/vacancy/", 10, log=lambda s: None,  # noqa: E731
                                               seen=seen, fetch=fetch, pause=0)
        items, info = run()
        # страница не открылась: заглушка приходит как есть (название и ссылка без текста), а не откладывается
        self.assertEqual([i["url"] for i in items], ["https://jobs.example.com/vacancy/1", failed])
        self.assertEqual((items[1]["title"], items[1]["text"]), ("З 2", ""))
        self.assertEqual(info["deferred"], 0)
        self.assertEqual(len(info["errors"]), 1)
        # fetch.py запомнил обе в seen: в следующий прогон страница деталей не открывается снова
        calls.clear()
        seen = {f"site-jobs.example.com:{i['id']}": {} for i in items}
        run(seen)
        self.assertEqual(calls, [self.base])
        # запрещённый адрес деталей (UnsafeURL из public_fetch) тоже даёт заглушку
        def unsafe(url):
            if url == self.base:
                return page_with(listing), url
            raise common.UnsafeURL("адрес запрещён")
        items, info = jsonld.collect([self.base], "/vacancy/", 10, log=lambda s: None, fetch=unsafe, pause=0)
        self.assertEqual([(i["title"], i["text"]) for i in items], [("З 1", ""), ("З 2", "")])
        self.assertEqual(info["deferred"], 0)

    def test_check_site_deferred_note(self):
        listing = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": n, "item": {
            "@type": "JobPosting", "title": f"Python {n}", "url": f"/vacancy/{n}"}} for n in range(10)]}

        def fetch(url):
            if url == self.base:
                return page_with(listing), url
            raise OSError("HTTP 403")
        res = srcedit.check_site(self.base, "", "", "", fetch=fetch, pause=0)
        self.assertEqual((res["ok"], res["found"], res["mode"]), (True, 3, "list"))
        self.assertNotIn("нет разметки", res["note"])
        self.assertIn("Разметка schema.org JobPosting на странице есть", res["note"])
        self.assertIn("откроются при сборе", res["note"])
        self.assertIn("max_details", res["note"])
        # заглушки без деталей и ни одной открытой страницы: тоже не «нет разметки»
        with mock.patch.object(srcedit.jsonld_src, "collect", return_value=([], {
                "pages": 1, "mode": "list", "links": 0, "details": 0, "deferred": 4, "errors": []})):
            res = srcedit.check_site(self.base, "", "", "", fetch=fetch, pause=0)
        self.assertNotIn("нет разметки", res["note"])
        self.assertIn("откроются при сборе", res["note"])

    def test_same_posting_block_and_itemlist(self):
        listed = {"@type": "ItemList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "item": {"@type": "JobPosting", "title": POSTING["title"],
                                                          "url": "/vacancy/101/?from=list", "identifier": "101"}}]}
        for blocks in ((POSTING, listed), (listed, POSTING)):
            [item] = jsonld.page_postings(page_with(*blocks), self.base, "s")[0]
            self.assertEqual(item["id"], "101")
            self.assertIn("бэкенд на Django", item["text"])  # полная вакансия важнее заглушки
        # то же за прогон на двух страницах: одна вакансия, детали не открываются
        second = self.base + "&page=2"
        calls = []
        items, _ = self.collect({self.base: page_with(POSTING), second: page_with(listed)}, start=[self.base, second], calls=calls)
        self.assertEqual([i["id"] for i in items], ["101"])
        self.assertEqual(calls, [self.base, second])
        # id стоит в конце пути у обеих ссылок, но пути разные: разные вакансии, id это хеш адреса
        a = {**POSTING, "url": "/vacancy/101"}
        b = {**POSTING, "url": "/vacancies/python-dev-101", "description": ""}
        self.assertEqual([i["id"] for i in jsonld.page_postings(page_with(a, b), self.base, "s")[0]],
                         [jsonld.vacancy_hash("https://jobs.example.com/vacancy/101"),
                          jsonld.vacancy_hash("https://jobs.example.com/vacancies/python-dev-101")])
        # / в конце пути: та же вакансия, детали не открываются
        block = {**POSTING, "identifier": None, "url": "/vacancy/python-dev"}
        listed = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": 1, "item": {
            "@type": "JobPosting", "title": POSTING["title"], "url": "/vacancy/python-dev/"}}]}
        calls = []
        items, _ = self.collect({self.base: page_with(block, listed)}, calls=calls)
        self.assertEqual(len(items), 1)
        self.assertIn("бэкенд на Django", items[0]["text"])
        self.assertEqual(calls, [self.base])

    def test_identifier_only_from_vacancy_params(self):
        item = jsonld.posting_item({**POSTING, "identifier": "555", "url": "/job?company=555&id=101"}, self.base, "s")
        self.assertNotEqual(item["id"], "555")
        self.assertEqual(item["id"], jsonld.vacancy_hash("https://jobs.example.com/job?company=555&id=101"))
        for query in ("id=555", "ID=555", "vacancy_id=555", "jobId=555", "vid=555", "Job=555"):
            item = jsonld.posting_item({**POSTING, "identifier": "555", "url": f"/job?{query}"}, self.base, "s")
            self.assertEqual(item["id"], "555", query)
        item = jsonld.posting_item({**POSTING, "identifier": "555", "url": "/job?page=555"}, self.base, "s")
        self.assertNotEqual(item["id"], "555")

    def test_hash_ignores_tracking(self):
        def item_id(url):
            return jsonld.posting_item({**POSTING, "identifier": None, "url": url}, self.base, "s")["id"]
        self.assertEqual(item_id("/vacancy/python-dev?pos=3"), item_id("/vacancy/python-dev?pos=7"))
        self.assertEqual(item_id("/vacancy/python-dev?pos=3"), item_id("/vacancy/python-dev"))
        self.assertEqual(item_id("/vacancy/python-dev?utm_source=tg&utm_medium=x&from=list#apply"), item_id("/vacancy/python-dev"))
        self.assertEqual(item_id("/vacancy/python-dev?FBCLID=1&ref=x&source=y&position=2&gclid=3&yclid=4"),
                         item_id("/vacancy/python-dev"))
        self.assertNotEqual(item_id("/vacancy?id=5"), item_id("/vacancy?id=6"))
        self.assertEqual(item_id("/vacancy?id=5&pos=1"), item_id("/vacancy?id=5"))
        self.assertEqual(jsonld.canon_url("https://x.example.com/v?q=a%20b&utm_x=1&city=nsk#f"), "https://x.example.com/v?q=a%20b&city=nsk")
        # режим ссылок: ссылки, разные только отслеживанием, открываются один раз
        calls = []
        pages = {self.base: '<a href="/vacancy/1?pos=1">a</a><a href="/vacancy/1?pos=2">b</a>',
                 "https://jobs.example.com/vacancy/1?pos=1": page_with({**POSTING, "url": None})}
        items, _ = self.collect(pages, calls=calls)
        self.assertEqual(len(items), 1)
        self.assertEqual(calls, [self.base, "https://jobs.example.com/vacancy/1?pos=1"])
        self.assertEqual(items[0]["id"], jsonld.vacancy_hash("https://jobs.example.com/vacancy/1"))


class TestRssDedup(unittest.TestCase):
    def test_same_item_in_two_feeds(self):
        item = {"source": "rss-x", "id": "job-1", "title": "Python", "url": "https://x.example.com/1", "published": "", "text": ""}
        other = {**item, "id": "job-2", "url": "https://x.example.com/2"}
        feeds = {"https://x.example.com/a.rss": [item], "https://x.example.com/b.rss": [dict(item), other]}
        with mock.patch.object(rss, "read_feed", side_effect=lambda url: [dict(i) for i in feeds[url]]), \
                mock.patch.object(rss, "PAUSE", 0):
            out = rss.fetch_rss({"feeds": list(feeds), "days": 0}, lambda s: None)
        self.assertEqual([i["id"] for i in out], ["job-1", "job-2"])


class TestDecodePage(unittest.TestCase):
    def test_charsets(self):
        text = "<p>Python-разработчик</p>"
        cp = text.encode("windows-1251")
        self.assertEqual(common.decode_page(cp, "text/html; charset=windows-1251"), text)
        self.assertEqual(common.decode_page(cp, 'text/html; charset="CP1251"'), text)
        meta = b'<html><head><meta charset="windows-1251"></head>' + cp
        self.assertIn("разработчик", common.decode_page(meta, "text/html"))
        meta2 = b'<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">' + cp
        self.assertIn("разработчик", common.decode_page(meta2, ""))
        self.assertEqual(common.decode_page(text.encode("utf-8"), ""), text)
        self.assertEqual(common.decode_page(codecs_bom() + text.encode("utf-8"), "text/html; charset=windows-1251"), text)
        # неизвестная или «не текстовая» кодировка: utf-8, битые байты заменяются, а не теряются
        self.assertIn("�", common.decode_page(cp, "text/html; charset=base64"))
        self.assertIn("�", common.decode_page(cp, "text/html; charset=nope-42"))
        self.assertEqual(common.decode_page(b"<meta charset=utf-16>ok", ""), "<meta charset=utf-16>ok")
        # кодеки есть, но чужие байты с replace не декодируют (UnicodeError): utf-8 с заменой, а не падение
        for charset in ("undefined", "idna", "punycode"):
            self.assertIn("�", common.decode_page(cp, f"text/html; charset={charset}"), charset)
            self.assertIn("�", common.decode_page(b'<meta charset="' + charset.encode() + b'">' + cp, ""), charset)
        self.assertEqual(common.decode_page("ok".encode(), "text/html; charset=undefined"), "ok")


def codecs_bom():
    import codecs
    return codecs.BOM_UTF8


class TestCharsetSite(MockSiteCase):
    def test_public_get_cp1251(self):
        body = "<html><body>Вакансия: Python-разработчик</body></html>".encode("windows-1251")
        Site.routes["/cp1251"] = (200, {"Content-Type": "text/html; charset=windows-1251"}, body)
        Site.routes["/cp1251-meta"] = (200, {"Content-Type": "text/html"},
                                       b'<html><head><meta charset="windows-1251"></head>' + body)
        page, final = common.public_get(self.base + "/cp1251")
        self.assertIn("Python-разработчик", page)
        self.assertEqual(final, self.base + "/cp1251")
        self.assertIn("Python-разработчик", common.public_get(self.base + "/cp1251-meta")[0])
        # public_fetch по-прежнему отдаёт пару (байты, адрес)
        data, final = common.public_fetch(self.base + "/cp1251")
        self.assertEqual(data, body)


class TestFetchMain(MockSiteCase):
    """fetch.py целиком на временной папке данных: сборщики подменены или ходят на поддельный сайт"""

    def setUp(self):
        import fetch
        self.fetch = fetch
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="fetch-test-"))
        self.calls = []
        Site.hits.clear()

    def tearDown(self):
        self.fetch.ROOT = self.fetch.CODE_ROOT
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_fetch(self, cfg, *args, sources=None):
        import contextlib
        import io
        (self.tmp / "config.json").write_text(json.dumps({"include": "python", "exclude": "(?!)", **cfg}), encoding="utf-8")
        out = io.StringIO()
        argv = ["fetch.py", "--root", str(self.tmp), "--date", "2026-12-17", *args]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(self.fetch, "SOURCES", sources or self.sources()), \
                mock.patch.object(self.fetch, "DETAILS", {}), mock.patch.object(jsonld, "PAUSE", 0), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.fetch.main()
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def seen(self):
        path = self.tmp / "state" / "seen.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def sources(self):
        def fake(cfg, log):
            self.calls.append(cfg.get("name"))
            item = {"source": "site-x", "id": "1", "title": "Python dev", "url": "https://x.example.com/1", "text": "текст"}
            return [dict(item), dict(item), {**item, "id": "2", "url": "https://x.example.com/2"}]
        return {"fake": (fake, None), "jsonld": (jsonld.fetch_jsonld, None)}

    def test_dedup_in_run(self):
        res = self.run_fetch({"a": {"use": "fake", "name": "a"}, "b": {"use": "fake", "name": "b"}})
        self.assertEqual(res["new"], 2)
        self.assertEqual(res["skipped"]["dup"], 4)
        index = json.loads((self.tmp / "inbox" / "2026-12-17" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(i["id"] for i in index), ["1", "2"])

    def test_section_exact(self):
        cfg = {"fake": {"name": "fake"}, "fake_freelance": {"use": "fake", "name": "fake_freelance"}}
        self.run_fetch(cfg, "--section", "fake", "--dry-run")
        self.assertEqual(self.calls, ["fake"])
        self.calls.clear()
        self.run_fetch(cfg, "--only", "fake", "--dry-run")
        self.assertEqual(sorted(self.calls), ["fake", "fake_freelance"])
        self.calls.clear()
        self.run_fetch(cfg, "--section", "fake_freelance,nope", "--dry-run")
        self.assertEqual(self.calls, ["fake_freelance"])
        self.assertFalse((self.tmp / "state" / "seen.json").exists())

    def test_broken_sources_in_summary(self):
        def dead(cfg, log):
            log("dead: ошибка https://dead.example.com: certificate verify failed")
            return []

        def partly(cfg, log):
            log("partly: ошибка https://x.example.com/2: timed out")
            return [{"source": "p", "id": "1", "title": "Python dev", "url": "https://x.example.com/1", "text": "т"}]

        def crash(cfg, log):
            raise RuntimeError("всё плохо")
        sources = {"dead": (dead, None), "partly": (partly, None), "crash": (crash, None), "quiet": (lambda c, log: [], None)}
        res = self.run_fetch({k: {} for k in sources}, sources=sources)
        self.assertEqual(sorted(res["failed"]), ["crash", "dead"])
        self.assertEqual(sorted(res["errors"]), ["crash", "dead", "partly"])
        self.assertIn("certificate", res["errors"]["dead"])
        self.assertEqual(res["empty"], ["quiet"])
        self.assertEqual(res["new"], 1)

    def test_second_run_refused(self):
        with self.fetch.state_lock(self.tmp) as free:
            self.assertTrue(free)
            with self.assertRaises(SystemExit) as stop:
                self.run_fetch({"fake": {}})
            self.assertEqual(stop.exception.code, common.FETCH_BUSY)
            self.run_fetch({"fake": {}}, "--dry-run")  # dry-run состояние не пишет, ему можно
        self.assertEqual(self.run_fetch({"fake": {}})["new"], 2)  # после первого сбора блокировка снята

    def test_broken_seen(self):
        cfg = {"fake": {}}
        self.run_fetch(cfg)
        self.run_fetch(cfg)  # второй прогон кладёт прошлую копию seen.prev.json
        path = self.tmp / "state" / "seen.json"
        whole = self.seen()
        path.write_bytes(path.read_bytes()[:40])
        self.assertEqual(self.run_fetch(cfg)["new"], 0)
        self.assertEqual(self.seen(), whole)
        self.assertEqual(len(list(path.parent.glob("seen.json.bad-*"))), 1)
        # копии нет: останавливаемся, а не тащим всё заново
        path.with_name("seen.prev.json").unlink()
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(SystemExit) as stop:
            self.run_fetch(cfg)
        self.assertIn("seen.json", str(stop.exception.code))
        self.assertEqual(path.read_text(encoding="utf-8"), "{")

    def test_no_jobposting_pages_in_seen(self):
        Site.routes["/cats"] = (200, {}, '<a href="/vacancy/1">Один</a><a href="/vacancy/cat">Категория</a>')
        Site.routes["/vacancy/cat"] = (200, {}, "<html>категория без разметки</html>")
        cfg = {"site_x": {"use": "jsonld", "pages": [self.base + "/cats"], "max_details": 5}}
        res = self.run_fetch(cfg, "--dry-run")
        self.assertEqual(res["new"], 1)
        self.assertEqual(self.seen(), {})  # dry-run ничего не пишет
        Site.hits.clear()
        self.run_fetch(cfg)
        key = "site-127.0.0.1:" + common.url_hash(self.base + "/vacancy/cat")
        self.assertEqual(self.seen()[key]["status"], "no_jobposting")
        self.assertEqual(Site.hits.count("/vacancy/cat"), 1)
        # следующий прогон не открывает ни вакансию, ни категорию
        Site.hits.clear()
        res = self.run_fetch(cfg)
        self.assertEqual(Site.hits, ["/cats"])
        self.assertEqual(res["new"], 0)


if __name__ == "__main__":
    unittest.main()
