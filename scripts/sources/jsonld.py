"""Любой сайт с разметкой schema.org JobPosting (JSON-LD).

Секция в config.json:
  "site_example_com": {"use": "jsonld", "pages": ["https://example.com/jobs?q=python"],
                       "link_pattern": "/vacancy/", "max_details": 20, "title": "Example Jobs"}

Сборщик открывает каждую страницу из pages и ищет <script type="application/ld+json"> с JobPosting
(один объект, массив, @graph, ItemList с item). Если на странице списка вакансий разметки нет,
собирает ссылки того же сайта, в адресе которых есть link_pattern (без него ищет /vacancy/, /jobs/
и похожие), и читает JobPosting на страницах вакансий: не больше max_details за прогон, с паузой.
У таких вакансий id это хеш адреса, поэтому уже виденные страницы второй раз не открываются.
Страницы без JobPosting (категории, фильтры) collect отдаёт в info["no_jobposting"], fetch.py
запоминает их в seen.json со статусом no_jobposting, и следующие прогоны их тоже не открывают.
Если в списке вакансии-заглушки (название и ссылка без описания), открываем их страницы
(тот же лимит max_details) и берём с них вакансию по порядку: с тем же адресом (ссылки заглушки или адреса
после редиректа), единственную на странице, с тем же identifier; иначе остаётся заглушка. id остаётся прежним.
Заглушка-якорь на той же странице (/jobs#job-1, и при /jobs/) деталей не открывает и берётся как есть.
Заглушка, на которую не хватило лимита max_details, в итог не идёт: придёт в следующий прогон. Заглушка,
чья страница не открылась (ошибка, 403, запрещённый адрес), берётся как есть: название и ссылка без текста.

id вакансии со своей ссылкой: identifier, только если он и есть номер в её адресе (конец пути /vacancy/101
или параметр ?id=101, ?vacancy_id=101 и т.п.), иначе хеш адреса без #фрагмента, параметров отслеживания
(utm_*, ref, from, pos...) и / в конце пути. Сайты кладут в identifier и id компании, тогда у всех её вакансий
id был бы общий, и после первой все следующие считались бы виденными. Вакансии различаются по id. Повтор id
на странице или за прогон это одна вакансия, только если путь адреса тот же (/vacancy/101 и /vacancy/101/?from=list),
иначе у повтора id это хеш адреса (/acme/jobs/1 и /beta/jobs/1 разные). Одна ссылка за прогон открывается один раз,
одна вакансия с разных страниц берётся один раз.

Адреса ввёл человек, поэтому ходим только через common.public_fetch: http(s), порты 80 и 443,
без локальных и частных адресов (и после редиректов), без hh.ru и kwork.ru.
"""
import html
import json
import math
import re
import time
import urllib.parse

from common import PAUSE, http_url, ld_texts, public_get, site_slug, to_text, url_hash

SAFE_ID = re.compile(r"[\w.-]{1,80}")
MAX_DETAILS_LIMIT = 100
MAX_POSTINGS = 500
# длины ограничены: страница чужая, и регулярка без границ на незакрытых кавычках перебирала бы её квадратично
LINK_RE = re.compile(r"<a\b[^<>]{0,1000}?\bhref\s*=\s*(?:\"([^\"<>]{0,2000})\"|'([^'<>]{0,2000})')", re.I)
MAX_MONTHS = 600
# без link_pattern: адреса, похожие на страницу одной вакансии
DEFAULT_LINK_RE = re.compile(r"/(?:vacanc\w*|vakans\w*|vacancy|jobs?|careers?|positions?|offers?|rabota)/[^/?#]+", re.I)
# параметры отслеживания: от них id вакансии не зависит (/vacancy/x?pos=3 и ?pos=7 одна вакансия)
TRACKING = {"ref", "from", "pos", "position", "source", "fbclid", "gclid", "yclid"}
# параметры, в которых сайты держат номер вакансии: identifier из других (?company=555) не берём
ID_PARAMS = {"id", "vacancy", "vacancy_id", "job", "job_id", "jobid", "vid"}
CURRENCY = {"RUB": "₽", "RUR": "₽", "USD": "$", "EUR": "€", "KZT": "₸"}
PERIOD = {"HOUR": "в час", "DAY": "в день", "WEEK": "в неделю", "MONTH": "в месяц", "YEAR": "в год"}
EMPLOYMENT = {"FULL_TIME": "полная занятость", "PART_TIME": "частичная занятость", "CONTRACTOR": "проектная работа",
              "TEMPORARY": "временная работа", "INTERN": "стажировка", "VOLUNTEER": "волонтёрство",
              "PER_DIEM": "подённая оплата", "OTHER": ""}


# ---------- разбор разметки ----------

def ld_scripts(page):
    """Все JSON-LD блоки страницы. Кривой JSON пропускаем, а не падаем"""
    out = []
    for raw in ld_texts(page):
        raw = raw.strip()
        raw = re.sub(r"^\s*(?:<!--|<!\[CDATA\[)|(?:-->|\]\]>)\s*$", "", raw).strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw, strict=False))
        except (ValueError, RecursionError):  # '[' * 100000: json уходит в рекурсию
            continue
    return out


def _types(node):
    t = node.get("@type")
    t = t if isinstance(t, list) else [t]
    return {str(x).rsplit("/", 1)[-1].rsplit(":", 1)[-1] for x in t if x}


def find_postings(data):
    """(JobPosting-ы, ссылки из ItemList без самих вакансий). Обходит массивы, @graph, ItemList и вложенные объекты"""
    postings, links = [], []

    def walk(node, depth):
        if depth > 10 or len(postings) >= MAX_POSTINGS:
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
            return
        if not isinstance(node, dict):
            return
        types = _types(node)
        if "JobPosting" in types:
            postings.append(node)
            return
        if "ListItem" in types:
            item = node.get("item")
            if isinstance(item, str):
                links.append(item)
            elif isinstance(item, dict) and "JobPosting" not in _types(item) and isinstance(item.get("url") or item.get("@id"), str) \
                    and not item.get("title"):
                links.append(item.get("url") or item.get("@id"))
            elif item is None and isinstance(node.get("url"), str):
                links.append(node["url"])
        for key, value in node.items():
            if key != "@context" and isinstance(value, (dict, list)):
                walk(value, depth + 1)

    walk(data, 0)
    return postings, links


TEXT_DEPTH, TEXT_WIDTH = 5, 50  # вложенность и длина списков в поле: разметка чужая


def _text(value, limit=300, depth=0):
    if isinstance(value, dict):
        value = value.get("name") or value.get("@value") or ""
    if isinstance(value, list):
        # каждый элемент считаем один раз и не глубже TEXT_DEPTH: вложенные списки иначе дают экспоненту
        if depth >= TEXT_DEPTH:
            return ""
        parts = (_text(v, limit, depth + 1) for v in value[:TEXT_WIDTH])
        value = ", ".join(t for t in parts if t)
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    value = html.unescape(str(value)[:max(4 * limit, 4000)])
    value = re.sub(r"<[^<>]*>", " ", value)
    # split() без аргумента режет и переводы строк: в шапку файла вакансии лишняя строка не попадёт
    return " ".join(value.split())[:limit]


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = float(str(value).replace(" ", "").replace(",", "."))
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(n) or n <= 0 or n >= 1e15:
        return None
    return int(n) if n == int(n) else round(n, 2)


def _money(n):
    return f"{n:,}".replace(",", " ") if isinstance(n, int) else str(n)


def salary_text(base):
    """baseSalary (MonetaryAmount с QuantitativeValue или числом) строкой: «от 150 000 до 250 000 ₽ в месяц»"""
    if isinstance(base, list):
        base = next((b for b in base if isinstance(b, (dict, int, float, str))), None)
    if base is None or isinstance(base, bool):
        return ""
    if not isinstance(base, dict):
        n = _num(base)
        return _money(n) if n else ""
    cur = base.get("currency") or ""
    unit = base.get("unitText") or ""
    value = base.get("value")
    lo, hi, exact = _num(base.get("minValue")), _num(base.get("maxValue")), None
    if isinstance(value, dict):
        lo = _num(value.get("minValue")) or lo
        hi = _num(value.get("maxValue")) or hi
        exact = _num(value.get("value"))
        unit = value.get("unitText") or unit
        cur = cur or value.get("currency") or ""
    else:
        exact = _num(value)
    if lo and hi and lo != hi:
        out = f"от {_money(lo)} до {_money(hi)}"
    elif lo or hi:
        out = f"от {_money(lo)}" if lo else f"до {_money(hi)}"
    elif exact:
        out = _money(exact)
    else:
        return ""
    cur = str(cur).strip().upper()
    tail = [CURRENCY.get(cur, cur[:6]), PERIOD.get(str(unit).strip().upper(), "")]
    return " ".join([out] + [t for t in tail if t])


def location_text(loc):
    places = loc if isinstance(loc, list) else [loc]
    out = []
    for place in places[:10]:
        city = ""
        if isinstance(place, dict):
            addr = place.get("address")
            if isinstance(addr, dict):
                city = _text(addr.get("addressLocality"), 80) or _text(addr.get("addressRegion"), 80)
            elif isinstance(addr, str):
                city = _text(addr, 80)
            city = city or _text(place.get("name"), 80)
        elif isinstance(place, str):
            city = _text(place, 80)
        if city and city not in out:
            out.append(city)
    return ", ".join(out)


def _list(value):
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int))]
    return [str(value)] if isinstance(value, (str, int)) and not isinstance(value, bool) else []


def is_remote(posting):
    return any(v.strip().upper() == "TELECOMMUTE" for v in _list(posting.get("jobLocationType")))


def identifier(posting):
    ident = posting.get("identifier")
    if isinstance(ident, list):
        ident = ident[0] if ident else None
    if isinstance(ident, dict):
        ident = ident.get("value") or ident.get("@value")
    if isinstance(ident, (int, str)) and not isinstance(ident, bool):
        ident = str(ident).strip()
        if SAFE_ID.fullmatch(ident) and ".." not in ident:
            return ident
    return ""


def _ident_in_path(ident, url):
    """identifier это конец последнего куска пути: /vacancy/101, /jobs/python-dev-101, /v/101.html"""
    if not ident:
        return False
    ident = ident.lower()
    last = urllib.parse.unquote(urllib.parse.urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1].lower()
    for tail in (last, re.sub(r"\.[a-z]{2,5}$", "", last)):
        if tail == ident or tail.endswith(("-" + ident, "_" + ident)):
            return True
    return False


def _ident_in_url(ident, url):
    """identifier это номер вакансии в её адресе: конец пути или значение параметра с номером вакансии
    (?id=101, ?vacancy_id=101). ?company=555 не в счёт: это id компании, а не вакансии"""
    if _ident_in_path(ident, url):
        return True
    query = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)[:50]
    return any(k.strip().lower() in ID_PARAMS and v.strip().lower() == ident.lower() for k, v in query)


def canon_url(url):
    """Адрес без #фрагмента, параметров отслеживания (utm_*, ref, from, pos...) и / в конце пути
    (/jobs/ и /jobs одна страница). Остальные параметры остаются как были, без перекодирования:
    ?id=5 и ?id=6 разные вакансии"""
    parts = urllib.parse.urlsplit(url)
    keep = []
    for pair in parts.query.split("&")[:100]:
        name = urllib.parse.unquote_plus(pair.split("=", 1)[0]).strip().lower()
        if pair and not (name.startswith("utm_") or name in TRACKING):
            keep.append(pair)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "&".join(keep), ""))


def vacancy_hash(url):
    """id вакансии из адреса, когда identifier не подходит"""
    return url_hash(canon_url(url))


def _path_key(url):
    """Хост и путь без параметров, #фрагмента и / в конце"""
    return _host(url) + urllib.parse.unquote(urllib.parse.urlsplit(url).path).rstrip("/")


def _url_key(url):
    """Адрес для сравнения: без #фрагмента, параметров отслеживания и / в конце пути"""
    query = urllib.parse.urlsplit(canon_url(url)).query
    return _path_key(url) + ("?" + query if query else "")


def _same_vacancy(a, b, ident_a="", ident_b=""):
    """Две вакансии это одна, только если путь адреса тот же (/vacancy/101 и /vacancy/101/?from=list)
    и совпал id или identifier. /acme/jobs/1 и /beta/jobs/1 с identifier 1 разные"""
    return _path_key(a["url"]) == _path_key(b["url"]) and (a["id"] == b["id"] or bool(ident_a and ident_a == ident_b))


def description_text(value):
    if not isinstance(value, str):
        return _text(value, 60000)
    value = value[:300000]
    # бывает HTML, экранированный ещё раз: &lt;p&gt;
    if "&lt;" in value and "<" not in value:
        value = html.unescape(value)
    return to_text(value)[:60000]


def posting_item(posting, page_url, source, fallback_url="", force_id=""):
    """Вакансия в формате fetch.py или None. Ссылки только http(s): javascript: и прочее отбрасываем"""
    title = _text(posting.get("title") or posting.get("name"), 200)
    if not title:
        return None
    raw_url = posting.get("url")
    url = ""
    if isinstance(raw_url, str) and raw_url.strip():
        url = http_url(urllib.parse.urljoin(page_url, raw_url.strip()))
    own_url = bool(url)
    url = url or http_url(fallback_url)
    if not url:
        return None
    ident = identifier(posting)
    if force_id:
        item_id = force_id
    elif own_url and ident and _ident_in_url(ident, url):
        item_id = ident
    elif own_url and canon_url(url) != canon_url(page_url):
        # identifier бывает id компании, общий у всех её вакансий: берём его, только если он есть в адресе
        item_id = vacancy_hash(url)
    elif own_url:
        # якорь на самой странице (/jobs#job-1): адрес без фрагмента у вакансий общий, в хеш идут фрагмент и название
        frag = urllib.parse.urlsplit(url).fragment
        item_id = url_hash(f"{canon_url(url)}#{frag}#{ident}#{title}")
    else:
        # без своей ссылки у нескольких вакансий одной страницы адрес общий: в хеш добавляем название
        item_id = url_hash(f"{url}#{ident}#{title}" if ident else url + "#" + title)
    formats = []
    if is_remote(posting):
        formats.append("удалёнка")
    for e in _list(posting.get("employmentType"))[:10]:
        e = _text(e, 40)
        label = EMPLOYMENT.get(e.upper().replace("-", "_").replace(" ", "_"), e.lower())
        if label and label not in formats:
            formats.append(label)
    exp = posting.get("experienceRequirements")
    months = _num(exp.get("monthsOfExperience")) if isinstance(exp, dict) else None
    if isinstance(exp, dict) and (months is not None or exp.get("monthsOfExperience") is not None):
        if months is None or months > MAX_MONTHS:
            experience = ""
        elif isinstance(months, int) and months >= 12 and months % 12 == 0:
            experience = f"от {months // 12} лет"
        else:
            experience = f"от {months} мес."
    else:
        experience = _text(exp, 120)
    posted = posting.get("datePosted")
    return {
        "source": source,
        "id": item_id,
        "title": title,
        "company": _text(posting.get("hiringOrganization"), 120),
        "salary": salary_text(posting.get("baseSalary") or posting.get("estimatedSalary")),
        "city": location_text(posting.get("jobLocation")),
        "formats": ", ".join(formats),
        "experience": experience,
        "skills": _text(posting.get("skills"), 300),
        "published": _text(posted, 25) if isinstance(posted, str) else "",
        "url": url,
        "text": description_text(posting.get("description")),
    }


def _merge(kept, other):
    """Одна вакансия дважды (отдельным блоком и в ItemList): полный текст важнее заглушки, пустые поля дополняем"""
    if not kept["text"] and other["text"]:
        for key, value in other.items():
            if value and key != "id":
                kept[key] = value
        return
    for key, value in other.items():
        if value and not kept.get(key):
            kept[key] = value


def _entries(page, page_url, source, fallback_url="", force_id="", dedup=True):
    """([(вакансия, identifier)], ссылки из ItemList). dedup: повторы по id не берём, а если один id у разных
    вакансий (общий identifier при разных путях адреса), у них id это хеш адреса"""
    found, links = [], []
    for block in ld_scripts(page):
        postings, more = find_postings(block)
        links += more
        for posting in postings:
            if len(found) >= MAX_POSTINGS:
                break
            item = posting_item(posting, page_url, source, fallback_url, force_id)
            if item:
                found.append((item, identifier(posting)))
    if not dedup:
        return found, links
    if not force_id:
        groups = {}
        for item, _ in found:
            groups.setdefault(item["id"], []).append(item)
        shared = {i for i, same in groups.items() if any(not _same_vacancy(same[0], x) for x in same[1:])}
        for item, _ in found:
            if item["id"] in shared:
                item["id"] = vacancy_hash(item["url"])
    out, index = [], {}
    for item, ident in found:
        if item["id"] in index:
            _merge(out[index[item["id"]]][0], item)
            continue
        index[item["id"]] = len(out)
        out.append((item, ident))
    return out, links


def page_postings(page, page_url, source, fallback_url="", force_id=""):
    """(вакансии, ссылки из ItemList) со страницы. Повторы по id не берём. Если один id у вакансий
    с разными адресами (общий identifier), у них id это хеш адреса"""
    entries, links = _entries(page, page_url, source, fallback_url, force_id)
    return [item for item, _ in entries], links


def _pick(entries, link, final="", ident=""):
    """Вакансия со страницы деталей, которая относится к ссылке, по порядку: тот же адрес, что у ссылки
    или у страницы после редиректа final (без #фрагмента, параметров отслеживания и / в конце пути);
    единственная вакансия на странице; тот же identifier. Нет такой: None"""
    keys = {_url_key(link)} | ({_url_key(final)} if final else set())
    frag = urllib.parse.urlsplit(link).fragment
    for item, _ in entries:
        other = urllib.parse.urlsplit(item["url"]).fragment
        # #фрагмент различает только якоря одной страницы (/jobs#job-1 и #job-2), а /vacancy/5#apply это /vacancy/5
        if _url_key(item["url"]) in keys and (frag == other or not frag or not other):
            return item
    if len(entries) == 1:
        return entries[0][0]
    for item, item_ident in entries:
        if ident and item_ident == ident:
            return item
    return None


def _host(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def vacancy_links(page, page_url, link_pattern="", extra=()):
    """Ссылки того же сайта на страницы вакансий: по части адреса link_pattern или по похожим путям"""
    host, base = _host(page_url), urllib.parse.urldefrag(page_url)[0]
    pattern = (link_pattern or "").strip().lower()
    out = []
    candidates = [m.group(1) or m.group(2) for m in LINK_RE.finditer(page or "")] + list(extra)
    for href in candidates:
        href = html.unescape(str(href or "")).strip()
        if not href or href.startswith("#"):
            continue
        url = http_url(urllib.parse.urldefrag(urllib.parse.urljoin(page_url, href))[0])
        if not url or url == base or _host(url) != host:
            continue
        parts = urllib.parse.urlsplit(url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        if pattern:
            if pattern not in path.lower():
                continue
        elif not DEFAULT_LINK_RE.search(parts.path):
            continue
        if url not in out:
            out.append(url)
    return out


# ---------- сбор ----------

def collect(pages, link_pattern="", max_details=20, log=print, seen=None, fetch=public_get, pause=None):
    """Общая часть сбора и проверки. Возвращает (вакансии, сводка). В сводке no_jobposting: пары
    («источник:хеш ссылки», ссылка) открытых страниц вакансий без JobPosting, fetch.py пишет их в seen"""
    pause = PAUSE if pause is None else pause
    max_details = max(1, min(MAX_DETAILS_LIMIT, int(max_details or 20)))
    items = []
    info = {"pages": 0, "mode": "", "links": 0, "details": 0, "deferred": 0, "errors": [], "exc": [], "no_jobposting": []}
    budget = max_details
    taken = {}  # id -> взятая вакансия
    taken_urls = set()  # адреса взятых вакансий (canon_url): эти ссылки в режиме ссылок не открываем
    # страницы вакансий, открытые за прогон (canon_url): ([(вакансия, identifier)], адрес после редиректа) или None
    details = {}

    def known(source, item_id):
        return seen is not None and f"{source}:{item_id}" in seen

    def have(item):
        """Эту вакансию уже взяли за прогон (может быть по другой ссылке: /vacancy/101 и /vacancy/101/?from=list)"""
        prev = taken.get(item["id"])
        return prev is not None and _same_vacancy(prev, item)

    def add(item):
        """Вакансия в итог, если такой ещё не брали за прогон (одна вакансия бывает на нескольких страницах).
        Ключ это id: вакансии без своей ссылки с общим адресом страницы, но разными id, остаются разными"""
        prev = taken.get(item["id"])
        if prev is not None and not _same_vacancy(prev, item):
            # тот же id у другой вакансии на другой странице: общий identifier, различаем по адресу
            item["id"] = vacancy_hash(item["url"])
            prev = taken.get(item["id"])
        if prev is not None:
            _merge(prev, item)
            return
        taken[item["id"]] = item
        taken_urls.add(canon_url(item["url"]))
        items.append(item)

    def open_detail(link, source, force_id):
        """([(вакансия, identifier)], адрес после редиректа) со страницы вакансии (с id force_id) или None,
        если она не открылась. Каждая страница открывается за прогон один раз"""
        nonlocal budget
        key = canon_url(link)
        if key in details:
            return details[key]
        budget -= 1
        details[key] = None
        link = urllib.parse.urldefrag(link)[0]  # #фрагмент серверу не нужен
        time.sleep(pause)
        try:
            detail, detail_final = fetch(link)
        except Exception as exc:  # noqa: BLE001
            info["errors"].append(f"{link[:120]}: {exc}")
            info["exc"].append(exc)
            log(f"jsonld {link[:120]}: {exc}")
            return None
        info["details"] += 1
        detail_final = detail_final or link
        details[key] = (_entries(detail, detail_final, source, fallback_url=link, force_id=force_id, dedup=False)[0], detail_final)
        return details[key]

    for n, page_url in enumerate(pages):
        if n:
            time.sleep(pause)
        try:
            page, final = fetch(page_url)
        except Exception as exc:  # noqa: BLE001  сайт недоступен или адрес запрещён: пишем и идём дальше
            info["errors"].append(f"{page_url[:120]}: {exc}")
            info["exc"].append(exc)
            log(f"jsonld {page_url[:120]}: {exc}")
            continue
        info["pages"] += 1
        page_final = final or page_url
        source = site_slug(page_final, "site")
        found, list_links = _entries(page, page_final, source, fallback_url=page_final)
        if found:
            info["mode"] = info["mode"] or "list"
            log(f"jsonld {page_url[:120]}: {len(found)} вакансий в разметке страницы")
            details.setdefault(canon_url(page_final), (found, page_final))
            for item, ident in found:
                link = item["url"]
                key = canon_url(link)
                # с текстом, уже виденная, взятая, с чужого сайта или якорь на этой же странице (/jobs#job-1):
                # страницу деталей не открываем, берём как есть
                if (item["text"] or known(source, item["id"]) or have(item) or _host(link) != _host(page_final)
                        or key == canon_url(page_final)):
                    add(item)
                    continue
                # заглушка из ItemList (название и ссылка без описания): полный текст на странице вакансии
                if key not in details and budget <= 0:
                    info["deferred"] += 1  # лимит кончился: заглушку не берём, придёт в следующий прогон
                    continue
                got = open_detail(link, source, item["id"])
                # страница не открылась (ошибка, 403, запрещённый адрес): заглушка как есть, без текста
                full = _pick(got[0], link, got[1], ident) if got else None
                if full:
                    full = dict(full)
                    for name, value in item.items():
                        if not full.get(name):
                            full[name] = value
                    full["id"], full["url"] = item["id"], link
                    item = full
                add(item)  # страница не открылась, на ней другая вакансия или разметки нет: остаётся заглушка
            continue
        links = vacancy_links(page, page_final, link_pattern, list_links)
        info["links"] += len(links)
        info["mode"] = info["mode"] or ("links" if links else "none")
        log(f"jsonld {page_url[:120]}: разметки на странице нет, ссылок на вакансии {len(links)}")
        for link in links:
            if budget <= 0:
                break
            if canon_url(link) in details or canon_url(link) in taken_urls:
                continue
            link_id = vacancy_hash(link)
            if known(source, link_id):
                continue
            got = open_detail(link, source, link_id)
            if got is None:
                continue
            got, detail_final = got
            if got:
                item = dict(_pick(got, link, detail_final) or got[0][0])
                item["url"] = link
                add(item)
            else:
                # категория, фильтр или страница без разметки: запомним, чтобы не тратить на неё лимит каждый прогон
                info["no_jobposting"].append((f"{source}:{link_id}", link))
    return items, info


def fetch_jsonld(cfg, log):
    pages = [p for p in cfg.get("pages") or [] if isinstance(p, str)][:20]
    if not pages:
        log("jsonld: в секции нет pages")
        return []
    items, info = collect(pages, cfg.get("link_pattern") or "", cfg.get("max_details") or 20, log, seen=cfg.get("_seen"))
    # fetch.py кладёт сюда список: страницы без вакансии он запишет в seen.json
    if isinstance(cfg.get("_no_jobposting"), list):
        cfg["_no_jobposting"].extend(info["no_jobposting"])
    deferred = f", {info['deferred']} заглушек ждут следующего прогона" if info.get("deferred") else ""
    log(f"jsonld: {len(items)} вакансий{deferred} ({cfg.get('title') or pages[0][:80]})")
    return items
