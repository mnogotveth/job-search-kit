"""Общие хелперы сборщика: HTTP, HTML в текст, ld+json, зарплата hh.

get() ходит на сайты из встроенных сборщиков. public_fetch() для адресов, которые ввёл человек
(свои сайты и RSS-ленты, кнопка «Проверить»): только http(s) на портах 80 и 443, без прокси,
адрес хоста проверяется при каждом соединении, в том числе после редиректа, и не может быть
локальным, частным, link-local, multicast или зарезервированным. hh.ru и kwork.ru отклоняются.
"""
import codecs
import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
PAUSE = 1.5
MAX_BYTES = 5_000_000  # ответ больше 5 МБ не читаем: страница вакансии столько не весит
FETCH_BUSY = 3  # код выхода fetch.py, если другой сбор уже идёт


def write_atomic(path, text):
    """Пишет во временный файл рядом и подменяет: при обрыве старый файл остаётся целым"""
    path = str(path)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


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
    # [^<>] вместо [^>]: на странице без закрывающих «>» регулярка не уходит в квадратичный перебор
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", raw or "")
    raw = re.sub(r"(?i)<li\b[^<>]*>", "- ", raw)
    raw = html.unescape(re.sub(r"<[^<>]*>", "", raw))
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


LD_OPEN_RE = re.compile(r"<script\b[^<>]{0,500}?\btype\s*=\s*[\"']?application/ld\+json[\"']?[^<>]{0,500}>", re.I)
MAX_LD_BLOCKS = 300


def ld_texts(page):
    """Содержимое всех <script type="application/ld+json"> страницы. Один линейный проход: открывающий
    тег регуляркой с ограниченной длиной, конец через find. Незакрытый тег обрывает поиск, а не
    запускает перебор до конца страницы от каждого такого тега"""
    page = page or ""
    low = page.lower()
    out, pos = [], 0
    while len(out) < MAX_LD_BLOCKS:
        m = LD_OPEN_RE.search(page, pos)
        if not m:
            break
        end = low.find("</script", m.end())
        if end < 0:
            break
        out.append(page[m.end():end])
        pos = end + 8
    return out


def ld_blocks(page):
    out = []
    for raw in ld_texts(page):
        try:
            out.append(json.loads(raw))
        except (ValueError, RecursionError):  # '[' * 100000: json уходит в рекурсию
            continue
    return out


# ---------- адреса, которые ввёл человек: защита от SSRF ----------

class UnsafeURL(ValueError):
    """Адрес нельзя открывать: не http(s), чужой порт, локальный или частный хост, hh.ru или kwork.ru"""


# Тестовый хук: тесты поднимают поддельный сайт на 127.0.0.1 и кладут сюда «127.0.0.1:<порт>»
# (через запятую можно несколько). Разрешаются только loopback-адреса и только с этим портом.
# Переменную выставляет только tests/; в обычной работе её нет и 127.0.0.1 закрыт
TEST_ALLOW_ENV = "JOBSEARCH_TEST_ALLOW_LOOPBACK"
PUBLIC_PORTS = (80, 443)

BLOCKED_SITES = (
    (re.compile(r"(?:^|\.)(?:hh\.ru|hh\.kz|hh\.uz|hh\.by)$|headhunter", re.I),
     "hh.ru блокирует частые запросы: его ищет только встроенный источник hh раз в день, отдельная проверка не нужна"),
    (re.compile(r"(?:^|\.)kwork\.ru$", re.I),
     "kwork.ru банит адрес примерно после 20 запросов за 20 минут: его собирает только встроенный источник kwork раз в день"),
)


IDNA_DOTS = re.compile("[\u002e\u3002\uff0e\uff61]")


def ascii_host(host):
    """Имя хоста в том виде, в каком его увидит DNS: латиница в нижнем регистре, IDN в xn--.
    getaddrinfo сам кодирует строку через IDNA (nameprep), поэтому «h\u00adh.ru» (мягкий перенос),
    «kw\u00bark.ru» или «\uff48\uff48.ru» (полноширинные буквы) ушли бы на hh.ru и kwork.ru. Имена, где
    не-ASCII буквы превращаются в обычную латиницу, не принимаем совсем"""
    host = str(host or "").strip()
    if host.isascii():
        return host.lower().rstrip(".")
    out = []
    for label in IDNA_DOTS.split(host):
        if label.isascii():
            out.append(label.lower())
            continue
        try:
            enc = label.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise UnsafeURL("в адресе сайта недопустимые символы")
        if not enc.startswith("xn--"):
            raise UnsafeURL("в адресе сайта символы, похожие на латиницу: впишите адрес обычными буквами")
        out.append(enc)
    return ".".join(out).rstrip(".")


def blocked_site(host):
    """Причина отказа для hh.ru и kwork.ru (и их поддоменов) или пустая строка"""
    try:
        host = ascii_host(host)
    except UnsafeURL as exc:
        return str(exc)
    for rx, why in BLOCKED_SITES:
        if rx.search(host):
            return why
    return ""


def _test_allowed():
    out = set()
    for part in os.environ.get(TEST_ALLOW_ENV, "").split(","):
        host, _, port = part.strip().rpartition(":")
        try:
            if ipaddress.ip_address(host).is_loopback and port.isdigit():
                out.add((host, int(port)))
        except ValueError:
            continue
    return out


def ip_public(ip):
    """Адрес в интернете, а не loopback, частная сеть, link-local, multicast, зарезервированный или 0.0.0.0"""
    try:
        addr = ipaddress.ip_address(str(ip).split("%", 1)[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return not (addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_multicast
                or addr.is_reserved or addr.is_unspecified or not addr.is_global)


def check_public_url(url):
    """(схема, хост, порт) адреса, который можно открыть, иначе UnsafeURL с понятной причиной.
    DNS здесь не смотрим: адрес хоста проверяется при соединении (resolve_public)"""
    url = str(url or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise UnsafeURL("адрес не разобрать")
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeURL("нужна ссылка http:// или https://")
    if "@" in parts.netloc:
        raise UnsafeURL("ссылка с логином и паролем не подходит")
    host = ascii_host(parts.hostname)
    if not host:
        raise UnsafeURL("нужна ссылка http:// или https://")
    port = port or (443 if scheme == "https" else 80)
    why = blocked_site(host)
    if why:
        raise UnsafeURL(why)
    if port not in PUBLIC_PORTS and (host, port) not in _test_allowed():
        raise UnsafeURL("подходят только обычные адреса сайтов (порты 80 и 443)")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise UnsafeURL("локальные адреса не открываем")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None and not ip_public(literal) and (str(literal), port) not in _test_allowed():
        raise UnsafeURL("адрес из локальной или частной сети не открываем")
    # 2130706433, 0x7f000001, 127.1, 017700000001: getaddrinfo читает их как IP (127.0.0.1).
    # У настоящих доменов последняя часть не число, поэтому такие формы не принимаем совсем
    if literal is None and re.fullmatch(r"\d+|0x[0-9a-f]*", host.rsplit(".", 1)[-1]):
        raise UnsafeURL("адрес сайта в виде числа не подходит: впишите имя сайта")
    return scheme, host, port


def public_url(url):
    """Адрес для запроса: хост в ASCII (как проверен), путь и параметры с кириллицей в %-кодировке"""
    scheme, host, port = check_public_url(url)
    parts = urllib.parse.urlsplit(str(url).strip())
    netloc = f"[{host}]" if ":" in host else host
    if parts.port:
        netloc += f":{parts.port}"
    safe = "/%:@!$&'()*+,;=-._~?"
    return urllib.parse.urlunsplit((scheme, netloc, urllib.parse.quote(parts.path, safe=safe),
                                    urllib.parse.quote(parts.query, safe=safe), ""))


def site_url_ok(url, domains):
    """Ссылка из config.json встроенного сборщика ведёт на его сайт: http(s), порт 80 или 443,
    хост из списка domains или его поддомен. Так секцию hirehi не направить на 127.0.0.1 или 169.254.169.254"""
    try:
        _, host, _ = check_public_url(url)
    except UnsafeURL:
        return False
    return any(host == d or host.endswith("." + d) for d in domains)


def resolve_public(host, port):
    """Адреса хоста для соединения. Если хоть один из них локальный или частный, отказ целиком:
    так не выйдет подсунуть DNS-ответ с 127.0.0.1 среди нормальных адресов"""
    try:
        infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise UnsafeURL(f"сайт {host} не найден (DNS)")
    allowed = _test_allowed()
    out = []
    for family, _, _, _, sockaddr in infos:
        ip = sockaddr[0]
        if not ip_public(ip) and (ip, port) not in allowed:
            raise UnsafeURL(f"сайт {host} указывает на локальный или частный адрес, такой не открываем")
        if (family, ip) not in out:
            out.append((family, ip))
    if not out:
        raise UnsafeURL(f"сайт {host} не найден (DNS)")
    return out


# Общий срок запроса: таймаут сокета срабатывает только на паузу между байтами, и сайт, который шлёт
# по байту раз в несколько секунд, держал бы проверку бесконечно. Поэтому public_fetch заводит срок,
# а когда он выходит, таймер обрывает все сокеты этого запроса (и его редиректов)
_TL = threading.local()


def _remaining(default):
    deadline = getattr(_TL, "deadline", None)
    if deadline is None:
        return default
    left = deadline - time.monotonic()
    if left <= 0:
        raise socket.timeout("timed out")
    return min(default, left) if default else left


def _connect_public(conn):
    """Соединение только с проверенным адресом: проверка и подключение к одному и тому же IP"""
    last = None
    for family, ip in resolve_public(conn.host, conn.port):
        try:
            sock = socket.create_connection((ip, conn.port), _remaining(conn.timeout), conn.source_address)
        except OSError as exc:
            last = exc
            continue
        _track(sock)
        return sock
    raise last or OSError("не удалось соединиться")


def _track(sock):
    socks = getattr(_TL, "socks", None)
    if socks is not None:
        socks.append(sock)


def _expire(state):
    state["expired"] = True
    for sock in list(state["socks"]):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class _PublicHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = _connect_public(self)


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        sock = _connect_public(self)
        # сертификат и имя проверяются по имени хоста из ссылки, а соединение идёт на проверенный IP.
        # Рукопожатие отдельно: TLS-сокет уже в списке на обрыв по общему сроку, медленный TLS тоже не висит
        sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
        _track(sock)
        sock.do_handshake()
        self.sock = sock


class _PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTPConnection, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self):
        super().__init__(context=ssl.create_default_context())

    def https_open(self, req):
        return self.do_open(_PublicHTTPSConnection, req, context=self._context)


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    """Каждый редирект проверяем так же, как первый адрес (а IP хоста ещё раз при соединении)"""
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        try:
            target = public_url(target)
        except UnsafeURL as exc:
            raise UnsafeURL(f"сайт перенаправил на адрес, который не открываем: {exc}")
        return super().redirect_request(req, fp, code, msg, headers, target)


# без прокси из окружения: иначе соединение шло бы к прокси, а не к проверенному адресу
_PUBLIC_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _PublicHTTPHandler, _PublicHTTPSHandler(), _PublicRedirect)


def _read_limited(resp, max_bytes):
    chunks, total = [], 0
    read = getattr(resp, "read1", None) or resp.read
    while total <= max_bytes:
        _remaining(0)
        chunk = read(65536)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def public_fetch(url, timeout=20, max_bytes=MAX_BYTES):
    """(байты, итоговый адрес после редиректов) для адреса, который ввёл человек. UnsafeURL, если адрес нельзя.
    timeout: общий срок на весь запрос с редиректами и чтением ответа, а не только на паузу между байтами"""
    data, final, _ = _public_fetch(url, timeout, max_bytes)
    return data, final


def _public_fetch(url, timeout=20, max_bytes=MAX_BYTES):
    """То же, что public_fetch, и третьим заголовок Content-Type (из него берём кодировку)"""
    url = public_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"})
    state = {"socks": [], "expired": False}
    _TL.deadline, _TL.socks = time.monotonic() + timeout, state["socks"]
    timer = threading.Timer(timeout, _expire, args=(state,))
    timer.daemon = True
    timer.start()
    try:
        with _PUBLIC_OPENER.open(req, timeout=timeout) as resp:
            data = _read_limited(resp, max_bytes)
            final = resp.geturl()
            ctype = str(resp.headers.get("Content-Type") or "")[:300]
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, UnsafeURL):
            raise exc.reason
        if state["expired"]:
            raise socket.timeout("timed out")
        raise
    except Exception:
        if state["expired"]:
            raise socket.timeout("timed out")
        raise
    finally:
        timer.cancel()
        _TL.deadline, _TL.socks = None, None
    if state["expired"]:
        raise socket.timeout("timed out")
    if len(data) > max_bytes:
        raise ValueError("ответ больше 5 МБ, отброшен")
    return data, final, ctype


CHARSET_RE = re.compile(r"""charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]{1,40})""", re.I)
META_CHARSET_RE = re.compile(rb"""<meta\b[^<>]{0,500}?charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]{1,40})""", re.I)
BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def _text_codec(name):
    """Имя кодировки, если это кодировка текста (а не base64, zlib, rot13 и т.п.), иначе пустая строка"""
    if isinstance(name, bytes):
        name = name.decode("ascii", "ignore")
    try:
        info = codecs.lookup(name.strip())
    except (LookupError, ValueError):
        return ""
    return info.name if getattr(info, "_is_text_encoding", True) else ""


def decode_page(data, content_type=""):
    """Байты страницы в текст: BOM, charset из Content-Type, <meta charset> в начале страницы, иначе utf-8.
    Битые байты заменяем, а не выбрасываем: кириллица в windows-1251 так не пропадёт целиком"""
    codec = ""
    for bom, name in BOMS:
        if data.startswith(bom):
            codec = name
            break
    if not codec:
        m = CHARSET_RE.search(content_type or "")
        codec = _text_codec(m.group(1)) if m else ""
    if not codec:
        m = META_CHARSET_RE.search(data[:8192])
        codec = _text_codec(m.group(1)) if m else ""
        # meta прочитали как ASCII, значит страница не в utf-16/32 (так же делают браузеры)
        codec = "utf-8" if codec.startswith(("utf-16", "utf-32")) else codec
    try:
        return data.decode(codec or "utf-8", "replace")
    except (LookupError, UnicodeError):  # undefined, idna, punycode: кодеки есть, но чужие байты с replace не берут
        return data.decode("utf-8", "replace")


def public_get(url, timeout=20):
    """Текст страницы по адресу, который ввёл человек. Кодировка из ответа или страницы (decode_page)"""
    data, final, ctype = _public_fetch(url, timeout)
    return decode_page(data, ctype), final


def url_hash(url):
    """Короткий стабильный id из адреса: когда у вакансии нет своего идентификатора"""
    return hashlib.sha1(str(url).encode("utf-8")).hexdigest()[:12]


def site_slug(url, prefix):
    """site-example.com / rss-example.com: имя источника в inbox из хоста"""
    host = (urllib.parse.urlsplit(str(url)).hostname or "site").lower()
    host = re.sub(r"^www\.", "", host)
    host = re.sub(r"[^a-z0-9.-]+", "-", host).strip(".-")[:60] or "site"
    return f"{prefix}-{host}"
