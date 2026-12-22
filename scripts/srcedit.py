"""Редактор источников для веб-интерфейса: схема секций config.json, фильтры словами, проверки.

- validate_section(): строгая проверка секции перед записью в config.json (типы, разрешённые ключи
  для известных сборщиков, длина строк, ссылки только http(s), имена каналов, регулярки компилируются).
- regex_words() / words_regex(): include/exclude словами-чипсами и обратно. Если регулярку нельзя
  однозначно разложить на слова, regex_words() возвращает None и интерфейс открывает её как есть.
- check_telegram(), check_site(), check_rss(): кнопка «Проверить». Сеть только через
  common.public_fetch (http(s), порты 80 и 443, без локальных и частных адресов, без hh.ru и kwork.ru).
- filter_test(): «Проверить на собранных», локально по inbox/ и state/seen.json, без сети.
"""
import datetime as dt
import json
import pathlib
import re
import urllib.parse

from common import UnsafeURL, check_public_url, http_url, public_fetch, public_get, site_slug
from sources import SOURCES
from sources import jsonld as jsonld_src
from sources import rss as rss_src
from sources.telegram import CHANNEL_RE, channel_found, parse_posts


class Invalid(ValueError):
    """Секция или фильтр не прошли проверку: текст ошибки для человека"""


# ---------- справочники ----------

# коды регионов hh.ru (параметр area): видно в адресе поиска на hh.ru после выбора региона
HH_AREAS = [("113", "Россия"), ("1", "Москва"), ("2", "Санкт-Петербург"), ("3", "Екатеринбург"), ("4", "Новосибирск"),
            ("66", "Нижний Новгород"), ("88", "Казань"), ("78", "Самара"), ("53", "Краснодар"), ("76", "Ростов-на-Дону"),
            ("99", "Уфа"), ("72", "Пермь"), ("26", "Воронеж"), ("54", "Красноярск"), ("68", "Омск"), ("104", "Челябинск"),
            ("90", "Томск"), ("95", "Тюмень")]

# секции, где главное это список строк: редактор «по строке на пункт»
LIST_FIELDS = {"hirehi": "urls", "jobtoo": "pages", "careerspace": "paths", "unjobs": "slices", "wellfound": "roles"}
FREELANCE = ("kwork", "flru", "freelanceru")
COMMON_HANDLED = ("enabled", "use", "kind", "title", "filter_include", "filter_exclude")


# ---------- проверки значений ----------

def _where(where):
    return f"«{where}»"


def v_bool(value, where):
    if not isinstance(value, bool):
        raise Invalid(f"{_where(where)}: нужно да или нет (true/false)")
    return value


def v_int(lo, hi):
    def check(value, where):
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise Invalid(f"{_where(where)}: целое число от {lo} до {hi}")
        return value
    return check


def v_num(lo, hi):
    def check(value, where):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise Invalid(f"{_where(where)}: число от {lo} до {hi}")
        return value
    return check


def v_str(limit=300, rx=None, hint=""):
    def check(value, where):
        if not isinstance(value, str):
            raise Invalid(f"{_where(where)}: нужна строка")
        value = value.strip()
        if len(value) > limit:
            raise Invalid(f"{_where(where)}: длиннее {limit} символов")
        if re.search(r"[\x00-\x1f\x7f]", value):
            raise Invalid(f"{_where(where)}: переводы строк и служебные символы не подходят")
        if rx is not None and value and not rx.fullmatch(value):
            raise Invalid(f"{_where(where)}: {hint or 'недопустимые символы'}")
        return value
    return check


def v_enum(*options):
    def check(value, where):
        if value not in options:
            raise Invalid(f"{_where(where)}: одно из {', '.join(map(str, options))}")
        return value
    return check


def v_regex(value, where):
    if not isinstance(value, str) or len(value) > 3000:
        raise Invalid(f"{_where(where)}: регулярное выражение строкой до 3000 символов")
    try:
        re.compile(value, re.I)
    except re.error as exc:
        raise Invalid(f"{_where(where)}: регулярное выражение с ошибкой: {exc}")
    return value


def v_filter(empty):
    """Фильтр строкой-регуляркой или {"words": [...]}: слова экранируются и склеиваются через |"""
    def check(value, where):
        if isinstance(value, dict):
            if set(value) - {"words"} or not isinstance(value.get("words"), list):
                raise Invalid(f"{_where(where)}: ожидается {{\"words\": [...]}}")
            return words_regex(value["words"], empty, where)
        return v_regex(value, where)
    return check


def v_url(public=False):
    def check(value, where):
        value = v_str(500)(value, where)
        if not http_url(value) or re.search(r"\s", value):
            raise Invalid(f"{_where(where)}: нужна ссылка http:// или https://")
        if public:
            try:
                check_public_url(value)
            except UnsafeURL as exc:
                raise Invalid(f"{_where(where)}: {exc}")
        return value
    return check


def v_list(item, lo=0, hi=100):
    def check(value, where):
        if not isinstance(value, list):
            raise Invalid(f"{_where(where)}: нужен список")
        if not lo <= len(value) <= hi:
            raise Invalid(f"{_where(where)}: от {lo} до {hi} пунктов")
        out = []
        for n, x in enumerate(value):
            x = item(x, f"{where}, пункт {n + 1}")
            if x in ("", None):
                continue
            if x not in out:
                out.append(x)
        if len(out) < lo:
            raise Invalid(f"{_where(where)}: нужен хотя бы {lo} пункт")
        return out
    return check


PARAM_KEY_RE = re.compile(r"[\w\[\].-]{1,40}")


def v_query(lists=True):
    """Параметры поиска как в адресной строке сайта: строки, числа, да/нет, списки строк"""
    def check(value, where):
        if not isinstance(value, dict) or len(value) > 30:
            raise Invalid(f"{_where(where)}: нужен набор параметров (до 30)")
        out = {}
        for k, v in value.items():
            if not isinstance(k, str) or not PARAM_KEY_RE.fullmatch(k):
                raise Invalid(f"{_where(where)}: имя параметра «{str(k)[:40]}»: буквы, цифры, _ . - [ ]")
            sub = f"{where}, {k}"
            if isinstance(v, bool) or (isinstance(v, int) and not isinstance(v, bool)):
                out[k] = v
            elif isinstance(v, str):
                out[k] = v_str(300)(v, sub)
            elif lists and isinstance(v, list):
                out[k] = v_list(lambda x, w: str(x) if isinstance(x, int) and not isinstance(x, bool) else v_str(300)(x, w), 0, 30)(v, sub)
            else:
                raise Invalid(f"{_where(sub)}: строка, число{', список' if lists else ''} или да/нет")
        return out
    return check


def v_channel(value, where):
    value = channel_name(value)
    if not value:
        raise Invalid(f"{_where(where)}: имя канала из латинских букв, цифр и _, от 4 до 32 символов")
    return value


def v_path(value, where):
    value = v_str(200)(value, where)
    if not value.startswith("/") or "//" in value or re.search(r"\s", value):
        raise Invalid(f"{_where(where)}: путь на сайте, начинается с /")
    return value


SLUG = v_str(120, re.compile(r"[\w.\-/]+"), "буквы, цифры, _ . - /")
COMMON = {
    "enabled": v_bool, "use": v_str(40), "kind": v_enum("вакансия", "заказ"), "days": v_int(1, 90),
    "title": v_str(80), "filter_include": v_filter(""), "filter_exclude": v_filter("(?!)"), "max_age_days": v_int(1, 365),
}
QUERIES = v_list(v_query(), 0, 20)
SCHEMAS = {
    "hh": {"queries": v_list(v_query(lists=False), 0, 20)},
    "hirehi": {"pages": v_int(1, 10), "urls": v_list(v_url(), 0, 50)},
    "habr": {"max_pages": v_int(1, 10), "queries": QUERIES},
    "getmatch": {"limit": v_int(1, 500), "queries": QUERIES, "max_pages": v_int(1, 20), "skip_abroad_onsite": v_bool},
    "persmarket": {"queries": QUERIES, "pages": v_int(1, 10), "per_page": v_int(1, 200)},
    "workaem": {"queries": QUERIES, "max_pages": v_int(1, 20), "skip_origins": v_list(v_str(40), 0, 20)},
    "unjobs": {"slices": v_list(SLUG, 0, 50), "pages": v_int(1, 10)},
    "geekjob": {"title_re": v_regex},
    "jobtoo": {"sitemap": v_url(), "slug_include": v_regex, "pages": v_list(v_url(), 0, 50), "page_include": v_regex},
    "careerspace": {"paths": v_list(v_path, 0, 50), "title_re": v_regex},
    "wellfound": {"roles": v_list(SLUG, 0, 50), "pages": v_int(1, 50), "check_details": v_bool, "allow_re": v_regex,
                  "title_re": v_regex},
    "telegram": {"channels": v_list(v_channel, 0, 200), "pages": v_int(1, 10)},
    "kwork": {"pause": v_num(0, 60), "max_created_days": v_int(1, 365), "trusted_categories": v_list(v_str(20), 0, 50),
              "queries": QUERIES, "include": v_regex, "exclude": v_regex},
    "flru": {"max_pages": v_int(1, 10), "kinds": v_list(v_str(40), 0, 10), "urls": v_list(v_url(), 0, 30),
             "trusted_urls": v_list(v_url(), 0, 30), "include": v_regex, "exclude": v_regex},
    "freelanceru": {"skip_premium": v_bool, "queries": QUERIES, "include": v_regex, "exclude": v_regex},
    "jsonld": {"pages": v_list(v_url(public=True), 1, 20), "link_pattern": v_str(200), "max_details": v_int(1, 100)},
    "rss": {"feeds": v_list(v_url(public=True), 1, 20)},
}
SECTION_KEY_RE = re.compile(r"[a-z][a-z0-9_]{1,60}")
GLOBAL_KEYS = {"days": v_int(1, 90), "max_details": v_int(1, 1000), "max_age_days": v_int(1, 365),
               "include": v_filter(""), "exclude": v_filter("(?!)")}


def generic_json(value, where, depth=0):
    """Проверка неизвестной секции: только JSON-значения разумного размера, ссылки только http(s)"""
    if depth > 5:
        raise Invalid(f"{_where(where)}: слишком глубокая вложенность")
    if isinstance(value, dict):
        if len(value) > 100:
            raise Invalid(f"{_where(where)}: больше 100 полей")
        out = {}
        for k, v in value.items():
            if not isinstance(k, str) or not PARAM_KEY_RE.fullmatch(k):
                raise Invalid(f"{_where(where)}: имя поля «{str(k)[:40]}»: буквы, цифры, _ . - [ ]")
            out[k] = generic_json(v, f"{where}.{k}" if depth else k, depth + 1)
        return out
    if isinstance(value, list):
        if len(value) > 200:
            raise Invalid(f"{_where(where)}: больше 200 пунктов")
        return [generic_json(v, where, depth + 1) for v in value]
    if isinstance(value, str):
        if len(value) > 3000:
            raise Invalid(f"{_where(where)}: строка длиннее 3000 символов")
        if "://" in value and re.match(r"\s*[a-z][a-z0-9+.-]*://", value, re.I) and not http_url(value):
            raise Invalid(f"{_where(where)}: ссылки только http:// или https://")
        return value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise Invalid(f"{_where(where)}: неподдерживаемое значение")


def validate_section(key, section, old=None):
    """Проверенная копия секции. old: текущая секция из config.json (для неизвестных полей и use).
    Поле, которого нет в схеме известного сборщика, пропускаем только если оно было и не менялось"""
    if not isinstance(key, str) or not SECTION_KEY_RE.fullmatch(key):
        raise Invalid("имя секции: латинские буквы в нижнем регистре, цифры и _")
    if not isinstance(section, dict):
        raise Invalid("секция должна быть JSON-объектом")
    if len(json.dumps(section, ensure_ascii=False)) > 100_000:
        raise Invalid("секция больше 100 КБ")
    existing = isinstance(old, dict) and bool(old)
    old = old if isinstance(old, dict) else {}
    use = section.get("use", old.get("use", key))
    if not isinstance(use, str):
        raise Invalid("«use»: нужна строка")
    # у существующей секции сборщик тот же: явный use или имя секции (у "telegram" это telegram)
    if existing and use != old.get("use", key):
        raise Invalid("тип источника (use) менять нельзя: удалите секцию и добавьте новую")
    # сборщик по SOURCES проверяем у новой секции; у существующей use тот же, что и был (интерфейс шлёт его
    # всегда), и секцию под сборщиком, которого здесь нет, можно сохранить через общие проверки JSON
    if not existing and "use" in section and section["use"] != key and section["use"] not in SOURCES:
        raise Invalid(f"«use»: нет такого сборщика {section['use'][:40]}")
    schema = SCHEMAS.get(use)
    if schema is None:
        if use in SOURCES:
            schema = {}
        else:
            # секция для сборщика, которого здесь нет: только общие проверки JSON
            return generic_json(section, key)
    out = {}
    for k, v in section.items():
        if k in COMMON:
            out[k] = COMMON[k](v, k)
        elif k in schema:
            out[k] = schema[k](v, k)
        elif k in old and old[k] == v:
            out[k] = generic_json(v, k)
        else:
            raise Invalid(f"неизвестное поле «{str(k)[:40]}» для источника {use}")
    if use in ("jsonld", "rss"):
        need = "pages" if use == "jsonld" else "feeds"
        if not out.get(need):
            raise Invalid(f"«{need}»: нужна хотя бы одна ссылка")
    return out


def validate_globals(payload, cfg):
    out = {}
    for k, v in payload.items():
        if k not in GLOBAL_KEYS:
            raise Invalid(f"неизвестная общая настройка «{str(k)[:40]}»")
        out[k] = GLOBAL_KEYS[k](v, k)
    return out


# ---------- фильтры словами ----------

TOKEN_RE = re.compile(r"\\b|\\[^A-Za-z0-9]|\\.|[.^$*+?{}\[\]()|\\]|[^\\.^$*+?{}\[\]()|]", re.S)


def regex_words(rx):
    """Слова из регулярки вида «python|\\bqa\\b|data scien». Пустая и «(?!)» дают пустой список.
    None, если есть что-то кроме слов, экранированных символов и \\b по краям"""
    rx = rx if isinstance(rx, str) else ""
    if rx in ("", "(?!)"):
        return []
    words = []
    for part in rx.split("|"):
        tokens = TOKEN_RE.findall(part)
        if "".join(tokens) != part:
            return None
        start = bool(tokens) and tokens[0] == "\\b"
        end = len(tokens) > int(start) and tokens[-1] == "\\b"
        body = tokens[int(start):len(tokens) - int(end)]
        text = ""
        for t in body:
            if t == "\\b" or (len(t) == 1 and t in ".^$*+?{}[]()|\\"):
                return None
            if t.startswith("\\"):
                if re.fullmatch(r"\\[A-Za-z0-9]", t):
                    return None  # \d, \w, \s и прочие классы это уже не слово
                text += t[1:]
            else:
                text += t
        if not text.strip() or text != text.strip():
            return None
        words.append({"t": text, "s": start, "e": end})
    return words


def words_regex(words, empty="", where="слова"):
    """Регулярка из слов: каждое через re.escape (пробел и дефис оставляем как есть), \\b по флагам, склейка через |"""
    if not isinstance(words, list) or len(words) > 200:
        raise Invalid(f"{_where(where)}: список слов (до 200)")
    pieces = []
    for w in words:
        if isinstance(w, str):
            text, start, end = w, False, False
        elif isinstance(w, dict) and isinstance(w.get("t"), str):
            text, start, end = w["t"], bool(w.get("s")), bool(w.get("e"))
        else:
            raise Invalid(f"{_where(where)}: слово должно быть строкой")
        text = " ".join(text.split())
        if not text:
            continue
        if len(text) > 80:
            raise Invalid(f"{_where(where)}: слово длиннее 80 символов")
        body = re.escape(text).replace("\\ ", " ").replace("\\-", "-")
        piece = ("\\b" if start else "") + body + ("\\b" if end else "")
        if piece not in pieces:
            pieces.append(piece)
    return "|".join(pieces) if pieces else empty


def filter_view(rx):
    """Для интерфейса: регулярка и, если раскладывается, слова"""
    rx = rx if isinstance(rx, str) else ""
    return {"regex": rx, "words": regex_words(rx)}


# ---------- секции для интерфейса ----------

def editor_of(key, section):
    use = section.get("use", key)
    if use == "telegram":
        return "telegram"
    if use in ("hh", "habr"):
        return use
    if use == "jsonld":
        return "site"
    if use == "rss":
        return "rss"
    if use in FREELANCE:
        return "freelance"
    if use in LIST_FIELDS:
        return "list"
    return "json"


def handled_keys(key, section):
    """Поля, у которых в интерфейсе свой редактор; остальное идёт в «Дополнительно (JSON)»"""
    editor, use = editor_of(key, section), section.get("use", key)
    extra = {"telegram": ("channels",), "hh": ("queries",), "habr": ("queries",), "site": ("pages", "link_pattern", "max_details"),
             "rss": ("feeds",), "list": (LIST_FIELDS.get(use, ""),), "freelance": tuple(section.keys()), "json": ()}[editor]
    return list(dict.fromkeys(k for k in COMMON_HANDLED + tuple(extra) if k))


def new_key(cfg, prefix, url):
    host = (urllib.parse.urlsplit(url).hostname or "site").lower()
    host = re.sub(r"^www\.", "", host)
    base = f"{prefix}_" + (re.sub(r"[^a-z0-9]+", "_", host).strip("_")[:40] or "site")
    key, n = base, 1
    while key in cfg:
        n += 1
        key = f"{base}_{n}"
    return key


def channel_name(value):
    """@канал, ссылка t.me/канал или t.me/s/канал в имя канала; пусто, если не похоже"""
    value = str(value or "").strip()
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z0-9_]+)/?(?:\?.*)?", value, re.I)
    if m:
        value = m.group(1)
    value = value.lstrip("@")
    return value if CHANNEL_RE.fullmatch(value) else ""


# ---------- проверки ----------

def _filters(include, exclude):
    try:
        return re.compile(include or "", re.I), re.compile(exclude or "(?!)", re.I)
    except re.error as exc:
        raise Invalid(f"фильтр с ошибкой: {exc}")


def _passes(item, inc, exc, by_text=False):
    probe = item.get("text", "") if by_text else item.get("title", "")
    return bool(inc.search(probe or "")) and not exc.search(item.get("title") or "")


def _examples(items, inc, exc, by_text=False, n=3):
    marked = [(it, _passes(it, inc, exc, by_text)) for it in items]
    ordered = [m for m in marked if m[1]] + [m for m in marked if not m[1]]
    return [{"title": it.get("title", "")[:160], "company": it.get("company", "")[:80], "salary": it.get("salary", "")[:80],
             "url": http_url(it.get("url")), "pass": ok} for it, ok in ordered[:n]]


def check_telegram(channel, days, include, exclude, fetch=public_get):
    name = channel_name(channel)
    if not name:
        raise Invalid("Имя канала: латинские буквы, цифры и _, от 4 до 32 символов. Можно @канал или ссылку t.me/канал.")
    page, _ = fetch(f"https://t.me/s/{name}")
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    posts = parse_posts(page, name, since)
    total = len(parse_posts(page, name))
    inc, exc = _filters(include, exclude)
    passed = sum(1 for p in posts if _passes(p, inc, exc, by_text=True))
    found = channel_found(page)
    note = "" if found else "Канал не найден или у него нет открытой веб-ленты t.me/s/. Проверьте имя."
    if found and not total:
        note = "Канал есть, но постов в веб-ленте не видно: возможно, он закрыт для просмотра без Telegram."
    return {"ok": found and total > 0, "kind": "telegram", "channel": name, "found": found, "total": total,
            "posts": len(posts), "days": days, "passed": passed, "examples": _examples(posts, inc, exc, by_text=True),
            "note": note}


NO_MARKUP = ("на странице нет разметки schema.org JobPosting: попросите Claude Code написать сборщик для этого сайта "
             "(«напиши сборщик для <ссылка> по образцу scripts/sources/»)")


def check_site(url, link_pattern, include, exclude, fetch=public_get, pause=1.0):
    """Проверка сайта со schema.org: страница списка и до 3 страниц вакансий"""
    items, info = jsonld_src.collect([url], link_pattern or "", 3, log=lambda s: None, fetch=fetch, pause=pause)
    inc, exc = _filters(include, exclude)
    passed = sum(1 for it in items if _passes(it, inc, exc))
    note = ""
    if not info["pages"]:
        note = "Страница не открылась: " + (info["errors"][0].split(": ", 1)[-1] if info["errors"] else "неизвестная ошибка")
    elif not items and info["mode"] == "none":
        note = NO_MARKUP[:1].upper() + NO_MARKUP[1:] + "." + (" Ссылок на вакансии с такой частью адреса тоже нет." if link_pattern else
                                                           " Если это страница со списком, укажите часть адреса страницы вакансии, например /vacancy/.")
    elif info["deferred"] or (not items and info["mode"] == "list"):
        # разметка есть, но вакансии в ней без описания (заглушки): их страницы откроются при сборе
        note = (f"Разметка schema.org JobPosting на странице есть. Для проверки открыли {info['details']} страниц вакансий, "
                f"остальные {info['deferred']} откроются при сборе (не больше max_details за раз).")
    elif not items:
        note = (f"Нашли {info['links']} ссылок на вакансии, открыли {info['details']}, но на этих страницах {NO_MARKUP}.")
    elif info["mode"] == "links":
        note = (f"На странице списка разметки нет, вакансии читаются по ссылкам: нашли {info['links']}, для проверки открыли "
                f"{info['details']}. При сборе откроем не больше max_details за раз.")
    return {"ok": bool(items), "kind": "site", "url": url, "found": len(items), "passed": passed, "mode": info["mode"],
            "links": info["links"], "details": info["details"], "examples": _examples(items, inc, exc), "note": note}


def check_rss(url, days, include, exclude, fetch=public_fetch):
    try:
        items = rss_src.read_feed(url, fetch=fetch)
    except UnsafeURL:
        raise
    except ValueError as exc:
        return {"ok": False, "kind": "rss", "url": url, "found": 0, "passed": 0, "examples": [], "note": f"Это не RSS или Atom: {exc}"}
    recent = rss_src.fresh(items, days)
    inc, exc = _filters(include, exclude)
    passed = sum(1 for it in recent if _passes(it, inc, exc))
    note = "" if items else "Лента прочиталась, но записей в ней нет. Проверьте ссылку: нужна лента (RSS или Atom), а не страница сайта."
    return {"ok": bool(items), "kind": "rss", "url": url, "found": len(items), "recent": len(recent), "days": days,
            "passed": passed, "examples": _examples(recent or items, inc, exc), "note": note}


# ---------- «Проверить на собранных»: локально ----------

def _read(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _json(path, default):
    try:
        return json.loads(_read(path) or "null") or default
    except ValueError:
        return default


def section_sources(key, sec):
    """Имена источников секции, как их пишет сборщик в inbox и state/seen.json (часть ключа до «:»):
    tg-<канал> у Telegram, site-<хост> и rss-<хост> у своих сайтов и лент (common.site_slug по ссылке
    из конфига; если сайт отвечает переадресацией на другой хост, имя знает только index.json),
    у остальных сборщиков имя самого сборщика (hh, habr, ...), а не ключ секции"""
    if not isinstance(sec, dict):
        return set()
    use = sec.get("use", key)
    if use == "telegram":
        return {f"tg-{c}" for c in sec.get("channels") or [] if isinstance(c, str)}
    if use in ("jsonld", "rss"):
        urls = sec.get("pages" if use == "jsonld" else "feeds") or []
        return {site_slug(u, "site" if use == "jsonld" else "rss") for u in urls if isinstance(u, str) and u.strip()}
    return {use} if isinstance(use, str) else set()


def own_filter_sources(cfg, seen_by_section=None):
    """Имена источников, у секций которых свои filter_include: общий фильтр к ним не относится.
    seen_by_section: {секция: имена источников из index.json} дополняет имена из конфига"""
    seen_by_section = seen_by_section or {}
    out, shared = set(), set()
    for key, sec in cfg.items():
        if not isinstance(sec, dict):
            continue
        names = section_sources(key, sec) | set(seen_by_section.get(key, ()))
        (out if "filter_include" in sec else shared).update(names)
    # один сборщик у двух секций (hh и hh_moscow с {"use": "hh"}): в seen.json их не различить,
    # такие записи остаются общему фильтру, если хоть одна из секций работает по общему
    return out - shared


def filter_test(root, cfg, include, exclude, section="", days=3):
    """Сколько вакансий из последних days дней сбора прошло бы фильтр. Без сети: inbox/ и state/seen.json"""
    inc, exc = _filters(include, exclude)
    root = pathlib.Path(root)
    inbox = root / "inbox"
    dates = sorted((p.name for p in inbox.glob("*") if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)),
                   reverse=True)[:days] if inbox.is_dir() else []
    # какие имена источников на деле были у секций при сборе: index.json хранит и секцию, и источник
    by_section = {}
    for d in dates:
        for it in _json(inbox / d / "index.json", []):
            if isinstance(it, dict) and isinstance(it.get("section"), str) and isinstance(it.get("source"), str):
                by_section.setdefault(it["section"], set()).add(it["source"])
    others = own_filter_sources(cfg, by_section)
    sec = cfg.get(section) if section else None
    sec_sources = set()
    if isinstance(sec, dict):
        # у сборщика на две секции (hh и hh_moscow) отсеянные в seen.json не различить: считаем их все
        sec_sources = section_sources(section, sec) | by_section.get(section, set())

    def mine(source, sect=""):
        # запись index.json с секцией: решает только секция. Имя источника у двух секций бывает общим
        # (hh и hh_moscow с {"use": "hh"}, два сайта на одном хосте), по нему чужие вакансии попали бы в счёт
        if sect:
            if section:
                return sect == section
            own = cfg.get(sect)
            return not (isinstance(own, dict) and "filter_include" in own)
        # seen.json и старые index.json без секции: только по имени источника
        if section:
            return source in sec_sources
        return source not in others

    items = []
    for d in dates:
        for it in _json(inbox / d / "index.json", []):
            if not isinstance(it, dict) or not mine(str(it.get("source", "")), str(it.get("section", ""))):
                continue
            src = str(it.get("source", ""))
            text = ""
            if src.startswith("tg-") and isinstance(it.get("file"), str) and re.fullmatch(r"inbox/[\w./-]+\.md", it["file"]) \
                    and ".." not in it["file"]:
                text = _read(root / it["file"]).split("## Текст вакансии", 1)[-1]
            items.append({"title": str(it.get("title", "")), "text": text, "tg": src.startswith("tg-"),
                          "company": str(it.get("company", "")), "url": it.get("url", "")})
    pass_list = [it for it in items if _passes(it, inc, exc, it["tg"])]
    drop_list = [it for it in items if it not in pass_list]
    seen = _json(root / "state" / "seen.json", {})
    filtered = []
    for k, v in seen.items() if isinstance(seen, dict) else []:
        if isinstance(v, dict) and v.get("status") == "filtered" and v.get("date") in dates and mine(str(k).split(":", 1)[0]):
            title = str(v.get("title", ""))
            # у постов Telegram в seen только первая строка: по ней и проверяем
            filtered.append({"title": title, "text": title, "tg": str(k).startswith("tg-")})
    back = [it for it in filtered if _passes(it, inc, exc, it["tg"])]
    short = lambda xs: [x["title"][:120] for x in xs[:3]]  # noqa: E731
    return {"dates": dates, "total": len(items), "passed": len(pass_list), "pass_examples": short(pass_list),
            "drop_examples": short(drop_list), "filtered": len(filtered), "filtered_back": len(back),
            "back_examples": short(back)}
