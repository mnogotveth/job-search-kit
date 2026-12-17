"""RSS и Atom ленты с вакансиями.

Секция в config.json:
  "rss_example_com": {"use": "rss", "feeds": ["https://example.com/jobs.rss"], "title": "Example"}

Разбор через expat (xml.parsers.expat) прямо в ElementTree. Объявление сущности (<!ENTITY>)
останавливает разбор на уровне парсера, в обработчике объявления, до того как сущность
где-то раскроется: так не пройдут ни внешние сущности, ни «бомба» из вложенных, в какой бы
кодировке ни была лента (поиск по байтам UTF-16 не видит, а парсер видит). Внешние DTD и
параметрические сущности не читаются. Размер ответа уже ограничен 5 МБ, ходим через
common.public_fetch (http(s), порты 80 и 443, без локальных и частных адресов, без hh.ru и kwork.ru).
Поля: title, link, pubDate/published/updated, description/summary/content в текст, id из guid/id
или хеш ссылки.
"""
import datetime as dt
import email.utils
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from xml.parsers import expat

from common import PAUSE, http_url, public_fetch, site_slug, to_text, url_hash

SAFE_ID = re.compile(r"[\w.-]{1,80}")
MAX_ITEMS = 300
TEXT_KEYS = ("encoded", "content", "description", "summary")


def _local(tag):
    return str(tag).rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _text(el):
    return "".join(el.itertext()).strip() if el is not None else ""


def parse_date(value):
    """RFC 822 (RSS) или ISO 8601 (Atom) в ISO-строку; непонятное возвращаем пустым"""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        when = email.utils.parsedate_to_datetime(value)
        if when:
            return when.isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
    except ValueError:
        pass
    m = re.match(r"\d{4}-\d{2}-\d{2}", value)
    return m.group(0) if m else ""


ENTITY_ERR = "в ленте объявлены XML-сущности, такую ленту не разбираем"


def _forbid(*_args):
    raise ValueError(ENTITY_ERR)


def _qname(name):
    # expat с namespace_separator="}" даёт «uri}имя», ElementTree пишет «{uri}имя»
    return "{" + name if "}" in name else name


def parse_xml(data):
    """Корень дерева ElementTree. Объявления сущностей (обычных, параметрических, внешних) дают
    ValueError в момент объявления, внешние ссылки не открываются, битый XML тоже ValueError"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    parser.buffer_text = True
    parser.StartElementHandler = lambda name, attrs: builder.start(_qname(name), {_qname(k): v for k, v in attrs.items()})
    parser.EndElementHandler = lambda name: builder.end(_qname(name))
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
        return builder.close()
    except expat.ExpatError as exc:
        raise ValueError(f"лента не читается как XML: {exc}")
    except AssertionError:
        raise ValueError("лента не читается как XML: пустой документ")


def _link(entry, base):
    best = ""
    for child in entry:
        if _local(child.tag) != "link":
            continue
        href = child.get("href")
        if href:  # Atom
            rel = (child.get("rel") or "alternate").lower()
            url = http_url(urllib.parse.urljoin(base, href.strip()))
            if url and rel == "alternate":
                return url
            best = best or url
        elif _text(child):  # RSS
            url = http_url(urllib.parse.urljoin(base, _text(child)))
            if url:
                return url
    return best


def parse_feed(data, base_url, source):
    """Вакансии из RSS 2.0, RSS 1.0 (RDF) или Atom. Битый XML даёт ValueError с понятным текстом"""
    root = parse_xml(data)
    items, ids = [], set()
    for entry in root.iter():
        if _local(entry.tag) not in ("item", "entry"):
            continue
        if len(items) >= MAX_ITEMS:
            break
        fields = {}
        for child in entry:
            name = _local(child.tag)
            if name not in fields:
                fields[name] = child
        title = " ".join(to_text(_text(fields.get("title"))).split())[:200]
        url = _link(entry, base_url)
        if not title or not url:
            continue
        guid = _text(fields.get("guid")) or _text(fields.get("id"))
        item_id = guid if SAFE_ID.fullmatch(guid or "") and ".." not in guid else url_hash(guid or url)
        if item_id in ids:
            continue
        ids.add(item_id)
        body = next((_text(fields[k]) for k in TEXT_KEYS if k in fields and _text(fields[k])), "")
        published = ""
        for key in ("pubdate", "published", "updated", "date", "issued", "modified"):
            if key in fields:
                published = parse_date(_text(fields[key]))
                if published:
                    break
        author = fields.get("author") or fields.get("creator")
        company = " ".join(to_text(_text(author)).split())[:120] if author is not None else ""
        items.append({
            "source": source, "id": item_id, "title": title, "company": company,
            "salary": "", "city": "", "published": published, "url": url,
            "text": to_text(body)[:60000],
        })
    return items


def fresh(items, days):
    """Только записи за последние days дней (без даты оставляем)"""
    if not days:
        return items
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    out = []
    for item in items:
        try:
            when = dt.datetime.fromisoformat(item["published"]) if item["published"] else None
        except ValueError:
            when = None
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        if when is None or when >= since:
            out.append(item)
    return out


def read_feed(url, fetch=public_fetch):
    data, final = fetch(url)
    return parse_feed(data, final or url, site_slug(final or url, "rss"))


def fetch_rss(cfg, log):
    feeds = [f for f in cfg.get("feeds") or [] if isinstance(f, str)][:20]
    out, taken = [], set()  # «источник:id» за прогон: одна запись бывает в нескольких лентах сайта
    for n, url in enumerate(feeds):
        if n:
            time.sleep(PAUSE)
        try:
            items = read_feed(url)
        except Exception as exc:  # noqa: BLE001  одна лента не роняет остальные
            log(f"rss {url[:120]}: {exc}")
            continue
        items = fresh(items, cfg.get("days", 3))
        log(f"rss {url[:120]}: {len(items)} записей за {cfg.get('days', 3)} дн.")
        for item in items:
            key = f"{item['source']}:{item['id']}"
            if key not in taken:
                taken.add(key)
                out.append(item)
    return out
